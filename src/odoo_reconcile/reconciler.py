from decimal import Decimal
from pathlib import Path
from typing import List, Optional

from .idempotency import IdempotencyStore
from .matcher import match_invoice
from .models import ReconciliationResult, SupplierInvoice
from .odoo_client import OdooRestClient
from .parser import parse_csv_invoice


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

        invoice = parse_csv_invoice(path)

        # Cek duplikasi via idempotency store
        if self.idempotency_store and self.idempotency_store.is_processed(invoice.invoice_number):
            result = ReconciliationResult(invoice=invoice, matched=False, odoo_ready=False)
            result.add_issue(
                "error",
                "duplicate_invoice",
                f"Faktur {invoice.invoice_number} sudah diproses sebelumnya (duplikasi).",
            )
            self.results.append(result)
            return result

        result = match_invoice(invoice, purchase_orders, tolerance=self.tolerance)

        # Kirim ke Odoo jika cocok dan diminta
        if submit_to_odoo and self.odoo_client:
            bill_data = {
                "invoice_number": invoice.invoice_number,
                "supplier_name": invoice.supplier_name,
                "total_amount": str(invoice.total_amount),
                "currency": invoice.currency,
                "lines": [
                    {
                        "sku": l.sku,
                        "description": l.description,
                        "quantity": str(l.quantity),
                        "unit_price": str(l.unit_price),
                        "line_total": str(l.line_total),
                    }
                    for l in invoice.lines
                ],
            }

            vendor_bill_id = None
            try:
                resp = self.odoo_client.create_draft_vendor_bill(
                    bill_data,
                    idempotency_key=invoice.invoice_number,
                )
                vendor_bill_id = str(resp.get("id", invoice.invoice_number))
            except Exception as exc:
                result.add_issue("error", "odoo_submit_error", str(exc))

            has_issues = any(i.severity in ("error", "warning") for i in result.issues)

            if vendor_bill_id and has_issues:
                # Draft Vendor Bill sudah dibuat terlebih dahulu; tandai
                # NEED_HUMAN_APPROVAL karena ada selisih harga/kuantitas atau error lainnya.
                reasons = [i.message for i in result.issues if i.severity in ("error", "warning")]
                try:
                    self.odoo_client.mark_needs_human_approval(
                        vendor_bill_id=vendor_bill_id,
                        reason="; ".join(reasons),
                    )
                except Exception as exc:
                    result.add_issue("error", "odoo_mark_error", str(exc))
            elif not vendor_bill_id:
                # Tidak dapat membuat Draft Vendor Bill, tandai error saja
                reasons = [i.message for i in result.issues if i.severity in ("error", "warning")]
                result.add_issue("error", "odoo_submit_skipped", "; ".join(reasons))

        if self.idempotency_store:
            po_nums = result.matched_purchase_orders
            self.idempotency_store.mark_processed(
                invoice.invoice_number,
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
        files = sorted(d.glob("*.csv")) + sorted(d.glob("*.CSV"))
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
