import datetime
import json
from decimal import Decimal
from unittest.mock import MagicMock, patch

import pytest
import requests

from odoo_reconcile import cli
from odoo_reconcile.idempotency import IdempotencyStore
from odoo_reconcile.matcher import match_invoice
from odoo_reconcile.models import InvoiceLine, SupplierInvoice
from odoo_reconcile.odoo_client import OdooRestClient
from odoo_reconcile.parser import _parse_decimal
from odoo_reconcile.reconciler import Reconciler


def _make_invoice(
    invoice_number="INV-TEST",
    supplier_name="PT Test",
    total=Decimal("1500000"),
    po_number=None,
    lines=None,
):
    if lines is None:
        lines = [
            InvoiceLine(
                sku="KA-001",
                description="Kabel",
                quantity=Decimal("10"),
                unit_price=Decimal("150000"),
                line_total=Decimal("1500000"),
            )
        ]
    return SupplierInvoice(
        invoice_number=invoice_number,
        supplier_name=supplier_name,
        invoice_date=datetime.date(2026, 11, 20),
        due_date=datetime.date(2026, 12, 20),
        total_amount=total,
        lines=lines,
        po_number=po_number,
    )


def _write_csv(path, rows):
    header = (
        "invoice_number,supplier_name,invoice_date,due_date,total_amount,"
        "currency,sku,description,quantity,unit_price,line_total"
    )
    body = "\n".join(rows)
    path.write_text(f"{header}\n{body}\n", encoding="utf-8")


def test_match_success():
    inv = _make_invoice(total=Decimal("4500000"))
    pos = [
        {
            "po_number": "PO-2026-001",
            "supplier_name": "PT Test",
            "total_amount": Decimal("4500000"),
            "lines": [{"sku": "KA-001", "quantity": 10, "unit_price": 150000}],
        }
    ]
    result = match_invoice(inv, pos)
    assert result.matched is True
    assert result.odoo_ready is True
    assert "PO-2026-001" in result.matched_purchase_orders


def test_no_matching_po():
    inv = _make_invoice(total=Decimal("4500000"))
    pos = [
        {
            "po_number": "PO-002",
            "supplier_name": "PT Lain",
            "total_amount": Decimal("4500000"),
            "lines": [],
        }
    ]
    result = match_invoice(inv, pos)
    assert result.matched is False
    assert result.odoo_ready is False
    assert any(i.code == "no_matching_po" for i in result.issues)


def test_price_discrepancy_not_odoo_ready():
    """Faktur dengan harga berbeda dari PO -> tidak odoo_ready, ada price_mismatch."""
    inv = _make_invoice(
        invoice_number="INV-PRICE",
        total=Decimal("2000000"),
        lines=[
            InvoiceLine(
                sku="KA-001",
                description="Kabel",
                quantity=Decimal("10"),
                unit_price=Decimal("200000"),
                line_total=Decimal("2000000"),
            )
        ],
    )
    pos = [
        {
            "po_number": "PO-2026-001",
            "supplier_name": "PT Test",
            "total_amount": Decimal("2000000"),
            "lines": [{"sku": "KA-001", "quantity": 10, "unit_price": 150000}],
        }
    ]
    result = match_invoice(inv, pos)
    assert result.matched is True
    assert result.odoo_ready is False
    assert any(i.code == "price_mismatch" for i in result.issues)


def test_quantity_discrepancy_not_odoo_ready():
    """Faktur dengan kuantitas berbeda dari PO -> ada quantity_mismatch."""
    inv = _make_invoice(
        invoice_number="INV-QTY",
        total=Decimal("3000000"),
        lines=[
            InvoiceLine(
                sku="KA-001",
                description="Kabel",
                quantity=Decimal("20"),
                unit_price=Decimal("150000"),
                line_total=Decimal("3000000"),
            )
        ],
    )
    pos = [
        {
            "po_number": "PO-2026-001",
            "supplier_name": "PT Test",
            "total_amount": Decimal("3000000"),
            "lines": [{"sku": "KA-001", "quantity": 10, "unit_price": 150000}],
        }
    ]
    result = match_invoice(inv, pos)
    assert result.matched is True
    assert result.odoo_ready is False
    assert any(i.code == "quantity_mismatch" for i in result.issues)


@pytest.mark.parametrize(
    "raw,expected",
    [
        ("1.250.000", Decimal("1250000")),
        ("1.250.000,50", Decimal("1250000.50")),
        ("46500.00", Decimal("46500.00")),
        ("1,250,000.50", Decimal("1250000.50")),
        ("1,250,000", Decimal("1250000")),
        ("120,000", Decimal("120000")),
        ("Rp 1.250.000", Decimal("1250000")),
        ("Rp 120.000", Decimal("120000")),
        ("IDR 46,500.00", Decimal("46500.00")),
        ("$1,200.00", Decimal("1200.00")),
        ("150.000", Decimal("150000")),
        ("0.125", Decimal("0.125")),
        ("1250,50", Decimal("1250.50")),
        ("-1.250.000,25", Decimal("-1250000.25")),
        ("", Decimal("0")),
        (None, Decimal("0")),
        ("bukan-angka", Decimal("0")),
    ],
)
def test_parse_decimal_mixed_formats(raw, expected):
    assert _parse_decimal(raw) == expected


def test_line_arithmetic_validation_rejects_mismatch():
    """Validasi aritmatika baris harus menolak line_total != quantity * unit_price."""
    inv = _make_invoice(
        total=Decimal("1500000"),
        lines=[
            InvoiceLine(
                sku="KA-001",
                description="Kabel",
                quantity=Decimal("10"),
                unit_price=Decimal("150000"),
                line_total=Decimal("1600000"),  # salah hitung (seharusnya 1500000)
            )
        ],
    )
    pos = [
        {
            "po_number": "PO-2026-001",
            "supplier_name": "PT Test",
            "total_amount": Decimal("1500000"),
            "lines": [{"sku": "KA-001", "quantity": 10, "unit_price": 150000}],
        }
    ]
    result = match_invoice(inv, pos)
    assert result.matched is False
    assert result.odoo_ready is False
    assert any(i.code == "line_total_mismatch" for i in result.issues)


def test_multi_po_same_supplier_selects_best_by_amount_and_po_number():
    """Satu supplier dengan banyak PO harus memilih 1 PO terbaik tanpa error line_not_in_po dari PO lain."""
    pos = [
        {
            "po_number": "PO-2026-001",
            "supplier_name": "PT Mitra Sejahtera",
            "total_amount": 4500000,
            "lines": [
                {"sku": "KA-001", "quantity": 10, "unit_price": 150000},
                {"sku": "SW-002", "quantity": 2, "unit_price": 1500000},
            ],
        },
        {
            "po_number": "PO-2026-002",
            "supplier_name": "PT Mitra Sejahtera",
            "total_amount": 1250000,
            "lines": [
                {"sku": "RT-003", "quantity": 1, "unit_price": 1250000},
            ],
        },
    ]

    # Pilih berdasarkan selisih total_amount terkecil (tanpa po_number di invoice)
    inv_by_amount = _make_invoice(
        invoice_number="INV-RT",
        supplier_name="PT Mitra Sejahtera",
        total=Decimal("1250000"),
        lines=[
            InvoiceLine(
                sku="RT-003",
                description="Router",
                quantity=Decimal("1"),
                unit_price=Decimal("1250000"),
                line_total=Decimal("1250000"),
            )
        ],
    )
    res1 = match_invoice(inv_by_amount, pos)
    assert res1.matched is True
    assert res1.odoo_ready is True
    assert res1.matched_purchase_orders == ["PO-2026-002"]
    assert not any(i.code == "line_not_in_po" for i in res1.issues)

    # Pilih berdasarkan po_number saat tersedia, meski total berbeda
    inv_by_po = _make_invoice(
        invoice_number="INV-KA",
        supplier_name="PT Mitra Sejahtera",
        total=Decimal("1500000"),
        po_number="PO-2026-001",
        lines=[
            InvoiceLine(
                sku="KA-001",
                description="Kabel",
                quantity=Decimal("10"),
                unit_price=Decimal("150000"),
                line_total=Decimal("1500000"),
            ),
            InvoiceLine(
                sku="SW-002",
                description="Switch",
                quantity=Decimal("2"),
                unit_price=Decimal("1500000"),
                line_total=Decimal("3000000"),
            ),
        ],
    )
    res2 = match_invoice(inv_by_po, pos)
    assert res2.matched is True
    assert res2.matched_purchase_orders == ["PO-2026-001"]
    assert not any(i.code == "line_not_in_po" for i in res2.issues)


def test_reconcile_directory_no_duplicate_reads_on_windows(tmp_path):
    """reconcile_directory harus membaca setiap file satu kali walau ekstensi huruf besar/kecil."""
    inv_dir = tmp_path / "invoices"
    inv_dir.mkdir()

    _write_csv(
        inv_dir / "nota_a.csv",
        ["INV-001,PT Mitra,2026-11-20,2026-12-20,1500000,IDR,KA-001,Kabel,10,150000,1500000"],
    )
    _write_csv(
        inv_dir / "nota_b.CSV",
        ["INV-002,PT Mitra,2026-11-20,2026-12-20,1500000,IDR,KA-001,Kabel,10,150000,1500000"],
    )
    (inv_dir / "scan_c.JPG").write_bytes(b"fake-image-bytes")
    (inv_dir / "ignored.txt").write_text("ignore", encoding="utf-8")

    pos = [
        {
            "po_number": "PO-1",
            "supplier_name": "PT Mitra",
            "total_amount": 1500000,
            "lines": [{"sku": "KA-001", "quantity": 10, "unit_price": 150000}],
        }
    ]
    store = IdempotencyStore(str(tmp_path / "processed.json"))
    reconciler = Reconciler(idempotency_store=store)

    img_inv = _make_invoice(invoice_number="INV-IMG", supplier_name="PT Mitra")
    with patch("odoo_reconcile.reconciler.extract_invoice_from_image", return_value=img_inv) as mock_ocr:
        results = reconciler.reconcile_directory(str(inv_dir), purchase_orders=pos)

    assert len(results) == 3
    assert mock_ocr.call_count == 1
    assert [r.invoice.invoice_number for r in results] == ["INV-001", "INV-002", "INV-IMG"]
    assert all(r.odoo_ready is True for r in results)


def test_composite_idempotency_key_allows_same_invoice_number_different_supplier(tmp_path):
    """Nomor faktur sama dari supplier berbeda tidak boleh dianggap duplikat."""
    inv_a = tmp_path / "inv_a.csv"
    inv_b = tmp_path / "inv_b.csv"
    _write_csv(
        inv_a,
        ["INV-001,PT Alpha,2026-11-20,2026-12-20,1500000,IDR,KA-001,Kabel,10,150000,1500000"],
    )
    _write_csv(
        inv_b,
        ["INV-001,PT Beta,2026-11-20,2026-12-20,1500000,IDR,KA-001,Kabel,10,150000,1500000"],
    )
    pos = [
        {
            "po_number": "PO-A",
            "supplier_name": "PT Alpha",
            "total_amount": 1500000,
            "lines": [{"sku": "KA-001", "quantity": 10, "unit_price": 150000}],
        },
        {
            "po_number": "PO-B",
            "supplier_name": "PT Beta",
            "total_amount": 1500000,
            "lines": [{"sku": "KA-001", "quantity": 10, "unit_price": 150000}],
        },
    ]

    store = IdempotencyStore(str(tmp_path / "processed.json"))
    reconciler = Reconciler(idempotency_store=store)

    res_a = reconciler.reconcile_file(str(inv_a), purchase_orders=pos)
    res_b = reconciler.reconcile_file(str(inv_b), purchase_orders=pos)
    res_a_dup = reconciler.reconcile_file(str(inv_a), purchase_orders=pos)

    assert res_a.odoo_ready is True
    assert res_b.odoo_ready is True
    assert res_a_dup.odoo_ready is False
    assert any(i.code == "duplicate_invoice" for i in res_a_dup.issues)
    assert store.is_processed("pt alpha::INV-001") is True
    assert store.is_processed("pt beta::INV-001") is True


def test_need_human_approval_workflow_with_mocked_odoo(tmp_path):
    """Selisih harga -> Draft Vendor Bill dibuat + status ditandai NEED_HUMAN_APPROVAL."""
    csv_file = tmp_path / "mismatch.csv"
    _write_csv(
        csv_file,
        ["INV-WARN-1,PT Mitra,2026-11-20,2026-12-20,2000000,IDR,KA-001,Kabel,10,200000,2000000"],
    )
    pos = [
        {
            "po_number": "PO-2026-001",
            "supplier_name": "PT Mitra",
            "total_amount": 1500000,
            "lines": [{"sku": "KA-001", "quantity": 10, "unit_price": 150000}],
        }
    ]

    mock_client = MagicMock(spec=OdooRestClient)
    mock_client.create_draft_vendor_bill.return_value = {"vendor_bill_id": 7788, "id": 9999}
    mock_client.mark_needs_human_approval.return_value = {"status": "NEED_HUMAN_APPROVAL"}

    store = IdempotencyStore(str(tmp_path / "processed.json"))
    reconciler = Reconciler(idempotency_store=store, odoo_client=mock_client)

    result = reconciler.reconcile_file(str(csv_file), purchase_orders=pos, submit_to_odoo=True)

    assert result.matched is True
    assert result.odoo_ready is False
    mock_client.create_draft_vendor_bill.assert_called_once()
    call_args, call_kwargs = mock_client.create_draft_vendor_bill.call_args
    payload = call_args[0]
    assert payload["vendor_name"] == "PT Mitra"
    assert payload["invoice_number"] == "INV-WARN-1"
    assert payload["invoice_date"] == "2026-11-20"
    assert payload["due_date"] == "2026-12-20"
    assert payload["currency"] == "IDR"
    assert len(payload["items"]) == 1
    assert call_kwargs["idempotency_key"] == "pt mitra::INV-WARN-1"

    mock_client.mark_needs_human_approval.assert_called_once()
    mark_kwargs = mock_client.mark_needs_human_approval.call_args.kwargs
    assert mark_kwargs["vendor_bill_id"] == "7788"
    assert "harga" in mark_kwargs["reason"].lower()

    entry = store.get("pt mitra::INV-WARN-1")
    assert entry is not None
    assert entry["status"] == "needs_review"


def test_need_human_approval_falls_back_to_id_field(tmp_path):
    """Jika response Odoo hanya mengembalikan 'id' (tanpa 'vendor_bill_id'), gunakan 'id'."""
    csv_file = tmp_path / "mismatch_fallback.csv"
    _write_csv(
        csv_file,
        ["INV-WARN-2,PT Mitra,2026-11-20,2026-12-20,2000000,IDR,KA-001,Kabel,10,200000,2000000"],
    )
    pos = [
        {
            "po_number": "PO-2026-001",
            "supplier_name": "PT Mitra",
            "total_amount": 1500000,
            "lines": [{"sku": "KA-001", "quantity": 10, "unit_price": 150000}],
        }
    ]

    mock_client = MagicMock(spec=OdooRestClient)
    mock_client.create_draft_vendor_bill.return_value = {"id": 4321}
    mock_client.mark_needs_human_approval.return_value = {"status": "NEED_HUMAN_APPROVAL"}

    store = IdempotencyStore(str(tmp_path / "processed.json"))
    reconciler = Reconciler(idempotency_store=store, odoo_client=mock_client)
    reconciler.reconcile_file(str(csv_file), purchase_orders=pos, submit_to_odoo=True)

    assert mock_client.mark_needs_human_approval.call_args.kwargs["vendor_bill_id"] == "4321"


def test_odoo_network_failure_does_not_lock_idempotency_store(tmp_path):
    """Kegagalan jaringan Odoo (timeout) tidak boleh menandai faktur sebagai sudah diproses."""
    csv_file = tmp_path / "timeout.csv"
    _write_csv(
        csv_file,
        ["INV-NET-1,PT Mitra,2026-11-20,2026-12-20,1500000,IDR,KA-001,Kabel,10,150000,1500000"],
    )
    pos = [
        {
            "po_number": "PO-2026-001",
            "supplier_name": "PT Mitra",
            "total_amount": 1500000,
            "lines": [{"sku": "KA-001", "quantity": 10, "unit_price": 150000}],
        }
    ]

    mock_client = MagicMock(spec=OdooRestClient)
    mock_client.create_draft_vendor_bill.side_effect = requests.Timeout("Odoo timeout")

    store_path = tmp_path / "processed.json"
    store = IdempotencyStore(str(store_path))
    reconciler = Reconciler(idempotency_store=store, odoo_client=mock_client)

    res_fail = reconciler.reconcile_file(str(csv_file), purchase_orders=pos, submit_to_odoo=True)
    assert any(i.code == "odoo_submit_error" for i in res_fail.issues)
    assert res_fail.matched is False
    assert res_fail.odoo_ready is False
    assert store.is_processed("pt mitra::INV-NET-1") is False

    # Retry setelah jaringan pulih harus berhasil dan baru mencatat ke idempotency store
    mock_client.create_draft_vendor_bill.side_effect = None
    mock_client.create_draft_vendor_bill.return_value = {"vendor_bill_id": "VB-100"}

    res_retry = reconciler.reconcile_file(str(csv_file), purchase_orders=pos, submit_to_odoo=True)
    assert res_retry.odoo_ready is True
    assert store.is_processed("pt mitra::INV-NET-1") is True


def test_odoo_mark_error_does_not_lock_idempotency_store(tmp_path):
    """Kegagalan pada mark_needs_human_approval juga tidak boleh mengunci idempotency store."""
    csv_file = tmp_path / "mark_err.csv"
    _write_csv(
        csv_file,
        ["INV-NET-2,PT Mitra,2026-11-20,2026-12-20,2000000,IDR,KA-001,Kabel,10,200000,2000000"],
    )
    pos = [
        {
            "po_number": "PO-2026-001",
            "supplier_name": "PT Mitra",
            "total_amount": 1500000,
            "lines": [{"sku": "KA-001", "quantity": 10, "unit_price": 150000}],
        }
    ]

    mock_client = MagicMock(spec=OdooRestClient)
    mock_client.create_draft_vendor_bill.return_value = {"vendor_bill_id": "VB-200"}
    mock_client.mark_needs_human_approval.side_effect = requests.ConnectionError("Koneksi putus")

    store = IdempotencyStore(str(tmp_path / "processed.json"))
    reconciler = Reconciler(idempotency_store=store, odoo_client=mock_client)

    res_fail = reconciler.reconcile_file(str(csv_file), purchase_orders=pos, submit_to_odoo=True)
    assert any(i.code == "odoo_mark_error" for i in res_fail.issues)
    assert store.is_processed("pt mitra::INV-NET-2") is False


def test_idempotency_store_mark_and_check_and_corrupt_raises(tmp_path):
    store_path = tmp_path / "processed.json"
    store = IdempotencyStore(str(store_path))

    assert store.is_processed("INV-001") is False

    store.mark_processed("INV-001", po_number="PO-2026-001", status="approved")
    assert store.is_processed("INV-001") is True
    entry = store.get("INV-001")
    assert entry is not None
    assert entry["po_number"] == "PO-2026-001"
    assert entry["status"] == "approved"

    # Pastikan file JSON tersimpan valid (atomic write) dan memuat ulang dengan benar
    reloaded = IdempotencyStore(str(store_path))
    assert reloaded.is_processed("INV-001") is True

    # File korup harus mengangkat error, tidak diam-diam mereset ke {}
    corrupt_path = tmp_path / "corrupt.json"
    corrupt_path.write_text("{corrupt json", encoding="utf-8")
    with pytest.raises(json.JSONDecodeError):
        IdempotencyStore(str(corrupt_path))


def test_cli_requires_po_file_and_reads_env_api_key(tmp_path, monkeypatch):
    csv_file = tmp_path / "nota.csv"
    _write_csv(
        csv_file,
        ["INV-CLI-1,PT Mitra,2026-11-20,2026-12-20,1500000,IDR,KA-001,Kabel,10,150000,1500000"],
    )
    po_file = tmp_path / "pos.json"
    po_file.write_text(
        json.dumps(
            {
                "purchase_orders": [
                    {
                        "po_number": "PO-CLI-1",
                        "supplier_name": "PT Mitra",
                        "total_amount": 1500000,
                        "lines": [{"sku": "KA-001", "quantity": 10, "unit_price": 150000}],
                    }
                ]
            }
        ),
        encoding="utf-8",
    )

    # --odoo-api-key tidak boleh ada lagi di CLI
    parser = cli._build_parser()
    with pytest.raises(SystemExit):
        parser.parse_args(["reconcile", str(csv_file), "--po-file", str(po_file), "--odoo-api-key", "secret"])

    # --po-file wajib diisi
    with pytest.raises(SystemExit):
        parser.parse_args(["reconcile", str(csv_file)])

    monkeypatch.setenv("ODOO_API_KEY", "env-secret-key")
    with patch("odoo_reconcile.cli.OdooRestClient") as mock_cls:
        mock_instance = mock_cls.return_value
        mock_instance.api_key = "env-secret-key"
        mock_instance.create_draft_vendor_bill.return_value = {"vendor_bill_id": "VB-CLI"}

        exit_code = cli.main(
            [
                "reconcile",
                str(csv_file),
                "--po-file",
                str(po_file),
                "--odoo-url",
                "https://odoo.example.com",
                "--submit",
                "--idempotency-store",
                str(tmp_path / "idem.json"),
            ]
        )

    assert exit_code == 0
    mock_cls.assert_called_once_with("https://odoo.example.com")
    mock_instance.create_draft_vendor_bill.assert_called_once()


def test_unmatched_no_po_does_not_lock_idempotency_store(tmp_path):
    """Faktur yang ditolak karena no_matching_po tidak boleh mengunci idempotency store."""
    csv_file = tmp_path / "no_po.csv"
    _write_csv(
        csv_file,
        ["INV-NOPO-1,PT Baru,2026-11-20,2026-12-20,1500000,IDR,KA-001,Kabel,10,150000,1500000"],
    )
    store = IdempotencyStore(str(tmp_path / "processed.json"))
    reconciler = Reconciler(idempotency_store=store)

    res_fail = reconciler.reconcile_file(str(csv_file), purchase_orders=[])
    assert res_fail.matched is False
    assert any(i.code == "no_matching_po" for i in res_fail.issues)
    assert store.is_processed("pt baru::INV-NOPO-1") is False

    # Setelah PO ditambahkan, faktur harus bisa diproses ulang
    pos = [
        {
            "po_number": "PO-BARU-1",
            "supplier_name": "PT Baru",
            "total_amount": 1500000,
            "lines": [{"sku": "KA-001", "quantity": 10, "unit_price": 150000}],
        }
    ]
    res_retry = reconciler.reconcile_file(str(csv_file), purchase_orders=pos)
    assert res_retry.matched is True
    assert res_retry.odoo_ready is True
    assert store.is_processed("pt baru::INV-NOPO-1") is True


def test_cli_submit_without_odoo_url_returns_error(tmp_path, capsys):
    """--submit tanpa --odoo-url harus mencetak pesan error ke stderr dan return 1."""
    csv_file = tmp_path / "nota.csv"
    _write_csv(
        csv_file,
        ["INV-CLI-2,PT Mitra,2026-11-20,2026-12-20,1500000,IDR,KA-001,Kabel,10,150000,1500000"],
    )
    po_file = tmp_path / "pos.json"
    po_file.write_text(json.dumps({"purchase_orders": []}), encoding="utf-8")

    exit_code = cli.main(
        [
            "reconcile",
            str(csv_file),
            "--po-file",
            str(po_file),
            "--submit",
            "--idempotency-store",
            str(tmp_path / "idem.json"),
        ]
    )
    captured = capsys.readouterr()
    assert exit_code == 1
    assert "Error: --odoo-url wajib diisi saat menggunakan --submit." in captured.err


def test_cli_status_labels(tmp_path, capsys):
    """Output terminal CLI harus membedakan SIAP ODOO, NEED_HUMAN_APPROVAL, dan DITOLAK / PERLU PERBAIKAN."""
    po_file = tmp_path / "pos.json"
    po_file.write_text(
        json.dumps(
            {
                "purchase_orders": [
                    {
                        "po_number": "PO-1",
                        "supplier_name": "PT Mitra",
                        "total_amount": 1500000,
                        "lines": [{"sku": "KA-001", "quantity": 10, "unit_price": 150000}],
                    }
                ]
            }
        ),
        encoding="utf-8",
    )

    csv_warn = tmp_path / "warn.csv"
    _write_csv(
        csv_warn,
        ["INV-WARN,PT Mitra,2026-11-20,2026-12-20,2000000,IDR,KA-001,Kabel,10,200000,2000000"],
    )
    code_warn = cli.main(
        [
            "reconcile",
            str(csv_warn),
            "--po-file",
            str(po_file),
            "--idempotency-store",
            str(tmp_path / "idem_warn.json"),
        ]
    )
    out_warn = capsys.readouterr().out
    assert code_warn == 1
    assert "Status: NEED_HUMAN_APPROVAL" in out_warn

    csv_reject = tmp_path / "reject.csv"
    _write_csv(
        csv_reject,
        ["INV-REJ,PT Asing,2026-11-20,2026-12-20,1500000,IDR,KA-001,Kabel,10,150000,1500000"],
    )
    code_reject = cli.main(
        [
            "reconcile",
            str(csv_reject),
            "--po-file",
            str(po_file),
            "--idempotency-store",
            str(tmp_path / "idem_rej.json"),
        ]
    )
    out_reject = capsys.readouterr().out
    assert code_reject == 1
    assert "Status: DITOLAK / PERLU PERBAIKAN" in out_reject
