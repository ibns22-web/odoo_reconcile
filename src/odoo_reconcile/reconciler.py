from datetime import date
from decimal import Decimal
from pathlib import Path
from typing import List, Optional

from .idempotency import IdempotencyStore
from .matcher import match_invoice
from .models import ReconciliationResult, SupplierInvoice
from .odoo_client import OdooRestClient
from .parser import extract_invoice_from_image, parse_csv_invoice

IMAGE_EXTENSIONS = {".png", ".jpg", ".jpeg", ".webp"}
SUPPORTED_EXTENSIONS = {".csv"} | IMAGE_EXTENSIONS


class Reconciler:
    def __init__(
        self,
        tolerance=Decimal("0.01"),
        idempotency_store: Optional[IdempotencyStore] = None,
        odoo_client: Optional[OdooRestClient] = None,
    ):
        self.tolerance = tolerance
        self.idempotency_store = idempotency_store
        self.odoo_client = odoo_client
        self.results: List[ReconciliationResult] = []

    def reconcile_file(
        self,
        path: str,
        purchase_orders: Optional[List[dict]] = None,
        submit_to_odoo: bool = False,
    ) -> ReconciliationResult:
        if purchase_orders is None:
            purchase_orders = []

        ext = Path(path).suffix.lower()
        if ext in IMAGE_EXTENSIONS:
            invoice = extract_invoice_from_image(path)
            if invoice is None:
                invoice = SupplierInvoice(
                    invoice_number=Path(path).stem,
                    supplier_name="",
                    invoice_date=date.today(),
                    due_date=None,
                    total_amount=Decimal("0"),
                    source_file=path,
                )
                result = ReconciliationResult(invoice=invoice, matched=False, odoo_ready=False)
                result.add_issue(
                    "error",
                    "image_extraction_failed",
                    f"Gagal mengekstrak data faktur dari gambar {path}",
                )
                self.results.append(result)
                return result
        else:
            invoice = parse_csv_invoice(path)

        idem_key = f"{invoice.supplier_name.strip().lower()}::{invoice.invoice_number.strip()}"

        # Cek duplikasi via idempotency store
        if self.idempotency_store and self.idempotency_store.is_processed(idem_key):
            result = ReconciliationResult(invoice=invoice, matched=False, odoo_ready=False)
            result.add_issue(
                "error",
                "duplicate_invoice",
                f"Faktur {invoice.invoice_number} sudah diproses sebelumnya (duplikasi).",
            )
            self.results.append(result)
            return result

        result = match_invoice(invoice, purchase_orders, tolerance=self.tolerance)

        # Kirim Draft Vendor Bill ke Odoo hanya saat invoice cocok dengan PO
        if submit_to_odoo and self.odoo_client and result.matched:
            bill_data = {
                "vendor_name": invoice.supplier_name,
                "invoice_number": invoice.invoice_number,
                "invoice_date": invoice.invoice_date.isoformat(),
                "due_date": invoice.due_date.isoformat() if invoice.due_date else None,
                "currency": invoice.currency,
                "items": [
                    {
                        "sku": l.sku,
                        "description": l.description,
                        "quantity": str(l.quantity),
                        "unit_price": str(l.unit_price),
                    }
                    for l in invoice.lines
                ],
            }

            vendor_bill_id = None
            try:
                resp = self.odoo_client.create_draft_vendor_bill(
                    bill_data,
                    idempotency_key=idem_key,
                )
                raw_bill_id = resp.get("vendor_bill_id")
                if raw_bill_id is None:
                    raw_bill_id = resp.get("id")
                if raw_bill_id is None:
                    raw_bill_id = invoice.invoice_number
                vendor_bill_id = str(raw_bill_id)
            except Exception as exc:
                result.add_issue("error", "odoo_submit_error", str(exc))

            if vendor_bill_id and not result.odoo_ready:
                # Draft Vendor Bill sudah dibuat; tandai NEED_HUMAN_APPROVAL
                # karena ada selisih harga/kuantitas atau masalah lainnya.
                reasons = [i.message for i in result.issues]
                try:
                    self.odoo_client.mark_needs_human_approval(
                        vendor_bill_id=vendor_bill_id,
                        reason="; ".join(reasons),
                    )
                except Exception as exc:
                    result.add_issue("error", "odoo_mark_error", str(exc))

        has_odoo_error = any(
            i.code in ("odoo_submit_error", "odoo_mark_error") for i in result.issues
        )
        if self.idempotency_store and result.matched and not has_odoo_error:
            po_nums = result.matched_purchase_orders
            self.idempotency_store.mark_processed(
                idem_key,
                po_number=po_nums[0] if po_nums else None,
                status="approved" if result.odoo_ready else "needs_review",
            )

        self.results.append(result)
        return result

    def reconcile_directory(
        self,
        directory: str,
        purchase_orders: Optional[List[dict]] = None,
        submit_to_odoo: bool = False,
    ) -> List[ReconciliationResult]:
        d = Path(directory)
        files = sorted(
            (f for f in d.iterdir() if f.is_file() and f.suffix.lower() in SUPPORTED_EXTENSIONS),
            key=lambda p: p.name.lower(),
        )
        results = []
        for f in files:
            results.append(
                self.reconcile_file(str(f), purchase_orders=purchase_orders, submit_to_odoo=submit_to_odoo)
            )
        return results

    def summary(self) -> str:
        if not self.results:
            return "Belum ada hasil rekonsiliasi."
        total = len(self.results)
        ready = sum(1 for r in self.results if r.odoo_ready)
        errors = sum(1 for r in self.results if any(i.severity == "error" for i in r.issues))
        warnings = sum(1 for r in self.results if any(i.severity == "warning" for i in r.issues))
        return (
            f"Total nota diproses: {total}\n"
            f"Siap masuk Odoo: {ready}\n"
            f"Ada error: {errors}\n"
            f"Ada peringatan: {warnings}"
        )
