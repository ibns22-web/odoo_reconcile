"""Antarmuka baris perintah untuk odoo-reconcile."""

import argparse
import json
import sys
from decimal import Decimal
from pathlib import Path
from typing import List

from .idempotency import IdempotencyStore
from .odoo_client import OdooRestClient
from .reconciler import Reconciler


def _load_purchase_orders(po_file: str) -> List[dict]:
    """Muat daftar Purchase Order dari file JSON."""
    p = Path(po_file)
    if not p.exists():
        raise FileNotFoundError(f"File PO tidak ditemukan: {po_file}")
    data = json.loads(p.read_text(encoding="utf-8"))
    if isinstance(data, dict):
        pos = data.get("purchase_orders")
    elif isinstance(data, list):
        pos = data
    else:
        pos = None
    if not isinstance(pos, list):
        raise ValueError(
            f"Format file PO tidak valid ({po_file}): harus berupa list atau objek dengan kunci 'purchase_orders'."
        )
    return pos


def _build_parser():
    parser = argparse.ArgumentParser(
        prog="odoo-reconcile",
        description="Rekonsiliasi nota supplier sebelum masuk ke Odoo ERP",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    rec = sub.add_parser("reconcile", help="Rekonsiliasi satu atau lebih file nota")
    rec.add_argument("path", help="Path file CSV atau direktori yang berisi file nota")
    rec.add_argument(
        "--po-file",
        type=str,
        required=True,
        help="Path ke file JSON daftar Purchase Order",
    )
    rec.add_argument("--report", action="store_true", help="Tampilkan ringkasan rekonsiliasi")
    rec.add_argument("--tolerance", type=str, default="0.01",
                     help="Toleransi selisih jumlah (default 0.01)")
    rec.add_argument("--odoo-url", type=str, default=None,
                     help="Base URL Odoo REST API (opsional)")
    rec.add_argument("--submit", action="store_true",
                     help="Kirim hasil ke Odoo (Draft Vendor Bill / NEED_HUMAN_APPROVAL)")
    rec.add_argument("--idempotency-store", type=str,
                     default="data/processed_invoices.json",
                     help="Path file penyimpanan idempotency (default data/processed_invoices.json)")

    return parser


def main(argv=None):
    parser = _build_parser()
    args = parser.parse_args(argv)

    if args.command == "reconcile":
        p = Path(args.path)
        if not p.exists():
            print(f"Path tidak ditemukan: {args.path}", file=sys.stderr)
            return 1

        if args.submit and not args.odoo_url:
            print(
                "Error: --odoo-url wajib diisi saat menggunakan --submit.",
                file=sys.stderr,
            )
            return 1

        purchase_orders = _load_purchase_orders(args.po_file)
        tolerance = Decimal(args.tolerance)
        idem_store = IdempotencyStore(args.idempotency_store)
        odoo_client = None
        if args.odoo_url:
            odoo_client = OdooRestClient(args.odoo_url)
            if args.submit and not odoo_client.api_key:
                print(
                    "Error: Environment variable ODOO_API_KEY wajib disetel saat menggunakan --submit.",
                    file=sys.stderr,
                )
                return 1

        reconciler = Reconciler(
            tolerance=tolerance,
            idempotency_store=idem_store,
            odoo_client=odoo_client,
        )

        if p.is_dir():
            results = reconciler.reconcile_directory(
                str(p), purchase_orders=purchase_orders, submit_to_odoo=args.submit
            )
        else:
            results = [
                reconciler.reconcile_file(
                    str(p), purchase_orders=purchase_orders, submit_to_odoo=args.submit
                )
            ]

        for r in results:
            print(f"\n=== {r.invoice.invoice_number} ({r.invoice.supplier_name}) ===")
            print(f"Total: {r.invoice.total_amount} {r.invoice.currency}")
            if r.odoo_ready:
                status_label = "SIAP ODOO"
            elif r.matched:
                status_label = "NEED_HUMAN_APPROVAL"
            else:
                status_label = "DITOLAK / PERLU PERBAIKAN"
            print(f"Status: {status_label}")
            for issue in r.issues:
                mark = "!!!" if issue.severity == "error" else ">>>"
                ref = f" [{issue.line_reference}]" if issue.line_reference else ""
                print(f"  {mark} {issue.code}{ref}: {issue.message}")

        if args.report:
            print("\n" + reconciler.summary())

        return 0 if all(r.odoo_ready for r in results) else 1

    return 1


if __name__ == "__main__":
    sys.exit(main())
