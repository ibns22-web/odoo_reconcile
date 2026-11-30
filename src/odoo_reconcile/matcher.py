from decimal import Decimal
from typing import List

from .models import ReconciliationResult, SupplierInvoice


def _amount_matches(actual, expected, tolerance):
    return abs(actual - expected) <= tolerance


def match_invoice(invoice, purchase_orders, tolerance=Decimal("0.01")):
    result = ReconciliationResult(invoice=invoice, matched=True)
    matched_pos = []

    for po in purchase_orders:
        po_supplier = str(po.get("supplier_name", "")).strip().lower()
        inv_supplier = invoice.supplier_name.strip().lower()
        if po_supplier != inv_supplier:
            continue

        po_total = Decimal(str(po.get("total_amount", "0")))
        if not _amount_matches(invoice.total_amount, po_total, tolerance):
            result.add_issue(
                "warning", "amount_mismatch",
                f"Jumlah invoice {invoice.total_amount} {invoice.currency} tidak sama dengan "
                f"PO {po.get('po_number')} yang tercatat {po_total} {invoice.currency}",
            )

        po_lines = {str(l.get("sku", "")).strip(): l for l in po.get("lines", [])}
        invoice_line_skus = {l.sku for l in invoice.lines if l.sku}

        missing_in_po = invoice_line_skus - set(po_lines.keys())
        missing_in_inv = set(po_lines.keys()) - invoice_line_skus

        if missing_in_po:
            result.add_issue(
                "error", "line_not_in_po",
                f"Baris berikut ada di invoice tetapi tidak ada di PO {po.get('po_number')}: "
                f"{', '.join(sorted(missing_in_po))}",
            )

        if missing_in_inv:
            result.add_issue(
                "warning", "line_not_in_invoice",
                f"Baris berikut ada di PO {po.get('po_number')} tetapi tidak ada di invoice: "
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

        matched_pos.append(str(po.get("po_number")))

    if not matched_pos:
        result.add_issue(
            "error", "no_matching_po",
            f"Tidak ditemukan purchase order yang cocok untuk supplier '{invoice.supplier_name}' "
            f"dengan total {invoice.total_amount} {invoice.currency}",
        )
        result.matched = False
        return result

    result.matched_purchase_orders = matched_pos
    result.matched = not any(i.severity == "error" for i in result.issues)
    # Draft bill tetap dibuat (matched=True), tapi butuh NEED_HUMAN_APPROVAL
    # bila ada selisih harga/kuantitas atau masalah lainnya.
    result.odoo_ready = result.matched and len(result.issues) == 0
    return result
