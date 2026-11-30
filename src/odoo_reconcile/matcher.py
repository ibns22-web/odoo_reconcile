from decimal import Decimal
from typing import List

from .models import ReconciliationResult, SupplierInvoice


def _amount_matches(actual, expected, tolerance):
    return abs(actual - expected) <= tolerance


def _select_best_po(invoice: SupplierInvoice, supplier_pos: List[dict]) -> dict:
    """Pilih satu PO terbaik milik supplier berdasarkan nomor PO atau selisih total terkecil."""
    inv_po = (getattr(invoice, "po_number", None) or "").strip().lower()
    if inv_po:
        for po in supplier_pos:
            if str(po.get("po_number", "")).strip().lower() == inv_po:
                return po

    inv_skus = {l.sku for l in invoice.lines if l.sku}

    def _score(po: dict):
        po_total = Decimal(str(po.get("total_amount", "0")))
        diff = abs(invoice.total_amount - po_total)
        po_skus = {str(l.get("sku", "")).strip() for l in po.get("lines", []) if l.get("sku")}
        overlap = len(inv_skus & po_skus)
        return (diff, -overlap)

    return min(supplier_pos, key=_score)


def match_invoice(invoice, purchase_orders, tolerance=Decimal("0.01")):
    result = ReconciliationResult(invoice=invoice, matched=True)

    for line in invoice.lines:
        if not _amount_matches(line.line_total, line.calculated_total, tolerance):
            result.add_issue(
                "error",
                "line_total_mismatch",
                f"SKU {line.sku or '-'}: total baris {line.line_total} != "
                f"{line.quantity} x {line.unit_price} ({line.calculated_total})",
                line_reference=line.sku or None,
            )

    inv_supplier = invoice.supplier_name.strip().lower()
    supplier_pos = [
        po for po in purchase_orders
        if str(po.get("supplier_name", "")).strip().lower() == inv_supplier
    ]

    if not supplier_pos:
        result.add_issue(
            "error", "no_matching_po",
            f"Tidak ditemukan purchase order yang cocok untuk supplier '{invoice.supplier_name}' "
            f"dengan total {invoice.total_amount} {invoice.currency}",
        )
        result.matched = False
        result.odoo_ready = False
        return result

    po = _select_best_po(invoice, supplier_pos)
    po_number = str(po.get("po_number"))

    po_total = Decimal(str(po.get("total_amount", "0")))
    if not _amount_matches(invoice.total_amount, po_total, tolerance):
        result.add_issue(
            "warning", "amount_mismatch",
            f"Jumlah invoice {invoice.total_amount} {invoice.currency} tidak sama dengan "
            f"PO {po_number} yang tercatat {po_total} {invoice.currency}",
        )

    po_lines = {str(l.get("sku", "")).strip(): l for l in po.get("lines", [])}
    invoice_line_skus = {l.sku for l in invoice.lines if l.sku}

    missing_in_po = invoice_line_skus - set(po_lines.keys())
    missing_in_inv = set(po_lines.keys()) - invoice_line_skus

    if missing_in_po:
        result.add_issue(
            "error", "line_not_in_po",
            f"Baris berikut ada di invoice tetapi tidak ada di PO {po_number}: "
            f"{', '.join(sorted(missing_in_po))}",
        )

    if missing_in_inv:
        result.add_issue(
            "warning", "line_not_in_invoice",
            f"Baris berikut ada di PO {po_number} tetapi tidak ada di invoice: "
            f"{', '.join(sorted(missing_in_inv))}",
        )

    for line in invoice.lines:
        if not line.sku:
            continue
        po_line = po_lines.get(line.sku)
        if not po_line:
            continue
        po_qty = Decimal(str(po_line.get("quantity", "0")))
        po_price = Decimal(str(po_line.get("unit_price", "0")))
        if line.quantity != po_qty:
            result.add_issue(
                "warning", "quantity_mismatch",
                f"SKU {line.sku}: qty invoice {line.quantity} != qty PO {po_qty}",
                line_reference=line.sku,
            )
        if line.unit_price != po_price:
            result.add_issue(
                "warning", "price_mismatch",
                f"SKU {line.sku}: harga invoice {line.unit_price} != harga PO {po_price}",
                line_reference=line.sku,
            )

    result.matched_purchase_orders = [po_number]
    result.matched = not any(i.severity == "error" for i in result.issues)
    # Draft bill tetap dibuat (matched=True), tapi butuh NEED_HUMAN_APPROVAL
    # bila ada selisih harga/kuantitas atau masalah lainnya.
    result.odoo_ready = result.matched and len(result.issues) == 0
    return result
