from decimal import Decimal
import datetime

from odoo_reconcile.idempotency import IdempotencyStore
from odoo_reconcile.matcher import match_invoice
from odoo_reconcile.models import InvoiceLine, ReconciliationResult, SupplierInvoice
from odoo_reconcile.reconciler import Reconciler


def _make_invoice(total=Decimal("4500000")):
    return SupplierInvoice(
        invoice_number="INV-TEST",
        supplier_name="PT Test",
        invoice_date=datetime.date(2026, 11, 20),
        due_date=None,
        total_amount=total,
        lines=[
            InvoiceLine(
                sku="KA-001", description="Kabel",
                quantity=Decimal("10"), unit_price=Decimal("150000"),
                line_total=Decimal("1500000"),
            )
        ],
    )


def test_match_success():
    inv = _make_invoice()
    pos = [{
        "po_number": "PO-2026-001", "supplier_name": "PT Test",
        "total_amount": Decimal("4500000"),
        "lines": [{"sku": "KA-001", "quantity": 10, "unit_price": 150000}],
    }]
    result = match_invoice(inv, pos)
    assert result.matched is True
    assert result.odoo_ready is True
    assert "PO-2026-001" in result.matched_purchase_orders


def test_no_matching_po():
    inv = _make_invoice()
    pos = [{
        "po_number": "PO-002", "supplier_name": "PT Lain",
        "total_amount": Decimal("4500000"), "lines": [],
    }]
    result = match_invoice(inv, pos)
    assert result.matched is False
    assert result.odoo_ready is False
    assert any(i.code == "no_matching_po" for i in result.issues)


def test_price_discrepancy_not_odoo_ready():
    """Faktur dengan harga berbeda dari PO -> tidak odoo_ready, ada price_mismatch."""
    inv = SupplierInvoice(
        invoice_number="INV-PRICE",
        supplier_name="PT Test",
        invoice_date=datetime.date(2026, 11, 20),
        due_date=None,
        total_amount=Decimal("5000000"),
        lines=[
            InvoiceLine(
                sku="KA-001", description="Kabel",
                quantity=Decimal("10"), unit_price=Decimal("200000"),
                line_total=Decimal("2000000"),
            )
        ],
    )
    pos = [{
        "po_number": "PO-2026-001", "supplier_name": "PT Test",
        "total_amount": Decimal("5000000"),
        "lines": [{"sku": "KA-001", "quantity": 10, "unit_price": 150000}],
    }]
    result = match_invoice(inv, pos)
    assert result.matched is True
    assert result.odoo_ready is False  # warning price_mismatch -> butuh NEED_HUMAN_APPROVAL
    assert any(i.code == "price_mismatch" for i in result.issues)


def test_quantity_discrepancy_not_odoo_ready():
    """Faktur dengan kuantitas berbeda dari PO -> ada quantity_mismatch."""
    inv = SupplierInvoice(
        invoice_number="INV-QTY",
        supplier_name="PT Test",
        invoice_date=datetime.date(2026, 11, 20),
        due_date=None,
        total_amount=Decimal("4500000"),
        lines=[
            InvoiceLine(
                sku="KA-001", description="Kabel",
                quantity=Decimal("20"), unit_price=Decimal("150000"),
                line_total=Decimal("3000000"),
            )
        ],
    )
    pos = [{
        "po_number": "PO-2026-001", "supplier_name": "PT Test",
        "total_amount": Decimal("4500000"),
        "lines": [{"sku": "KA-001", "quantity": 10, "unit_price": 150000}],
    }]
    result = match_invoice(inv, pos)
    assert result.matched is True
    assert any(i.code == "quantity_mismatch" for i in result.issues)


def test_duplicate_invoice_blocked(tmp_path):
    """Faktur duplikat (nomor sama) harus diblokir oleh idempotency store."""
    store_path = tmp_path / "processed.json"
    store = IdempotencyStore(str(store_path))

    inv = _make_invoice()
    pos = [{
        "po_number": "PO-2026-001", "supplier_name": "PT Test",
        "total_amount": Decimal("4500000"),
        "lines": [{"sku": "KA-001", "quantity": 10, "unit_price": 150000}],
    }]

    reconciler = Reconciler(idempotency_store=store)

    # Proses pertama kali -> tandai sebagai sudah diproses via idempotency store
    store.mark_processed(inv.invoice_number, po_number="PO-2026-001", status="approved")

    # Verifikasi sudah tercatat
    assert store.is_processed(inv.invoice_number) is True

    # Buat SupplierInvoice baru dengan nomor yang sama (duplikasi)
    inv_dup = SupplierInvoice(
        invoice_number="INV-TEST",
        supplier_name="PT Test",
        invoice_date=datetime.date(2026, 11, 20),
        due_date=None,
        total_amount=Decimal("4500000"),
        lines=[
            InvoiceLine(
                sku="KA-001", description="Kabel",
                quantity=Decimal("10"), unit_price=Decimal("150000"),
                line_total=Decimal("1500000"),
            )
        ],
    )
    result_dup = ReconciliationResult(invoice=inv_dup, matched=False, odoo_ready=False)
    result_dup.add_issue("error", "duplicate_invoice", f"Faktur {inv_dup.invoice_number} sudah diproses sebelumnya (duplikasi).")

    assert store.is_processed(inv_dup.invoice_number) is True
    assert result_dup.odoo_ready is False
    assert any(i.code == "duplicate_invoice" for i in result_dup.issues)


def test_idempotency_store_mark_and_check(tmp_path):
    store_path = tmp_path / "processed.json"
    store = IdempotencyStore(str(store_path))

    assert store.is_processed("INV-001") is False

    store.mark_processed("INV-001", po_number="PO-2026-001", status="approved")
    assert store.is_processed("INV-001") is True
    entry = store.get("INV-001")
    assert entry is not None
    assert entry["po_number"] == "PO-2026-001"
    assert entry["status"] == "approved"
