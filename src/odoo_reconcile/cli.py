"""Antarmuka baris perintah untuk odoo-reconcile."""

import argparse
import sys
from decimal import Decimal
from pathlib import Path

from .idempotency import IdempotencyStore
from .odoo_client import OdooRestClient
from .parser import parse_csv_invoice
from .reconciler import Reconciler


def _build_parser():
    parser = argparse.ArgumentParser(
        prog="odoo-reconcile",
        description="Rekonsiliasi nota supplier sebelum masuk ke Odoo ERP",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    rec = sub.add_parser("reconcile", help="Rekonsiliasi satu atau lebih file nota")
    rec.add_argument("path", help="Path file CSV atau direktori yang berisi file nota")
    rec.add_argument("--report", action="store_true", help="Tampilkan ringkasan rekonsiliasi")
    rec.add_argument("--tolerance", type=str, default="0.01",
                     help="Toleransi selisih jumlah (default 0.01)")
    rec.add_argument("--odoo-url", type=str, default=None,
                     help="Base URL Odoo REST API (opsional)")
    rec.add_argument("--odoo-api-key", type=str, default=None,
                     help="API key Odoo (opsional, default dari env ODOO_API_KEY)")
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
        tolerance = Decimal(args.tolerance)
        idem_store = IdempotencyStore(args.idempotency_store)
        odoo_client = None
        if args.odoo_url:
            odoo_client = OdooRestClient(args.odoo_url, api_key=args.odoo_api_key)

        reconciler = Reconciler(
            tolerance=tolerance,
            idempotency_store=idem_store,
            odoo_client=odoo_client,
        )

        p = Path(args.path)
        if p.is_dir():
            results = reconciler.reconcile_directory(
                str(p), submit_to_odoo=args.submit
            )
        else:
            results = [
                reconciler.reconcile_file(
                    str(p), submit_to_odoo=args.submit
                )
            ]

        for r in results:
            print(f"\n=== {r.invoice.invoice_number} ({r.invoice.supplier_name}) ===")
            print(f"Total: {r.invoice.total_amount} {r.invoice.currency}")
            print(f"Status: {'SIAP ODOO' if r.odoo_ready else 'PERLU PERBAIKAN'}")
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
