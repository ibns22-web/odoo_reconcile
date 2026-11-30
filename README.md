# odoo-reconcile

Prototype Python untuk mengotomatiskan rekonsiliasi nota supplier sebelum data masuk ke Odoo ERP.

## Struktur proyek

```
odoo_reconcile/
├── pyproject.toml
├── README.md
├── config.example.yaml
├── data/
│   └── sample_invoice.csv
├── src/
│   └── odoo_reconcile/
│       ├── __init__.py
│       ├── models.py
│       ├── parser.py
│       ├── matcher.py
│       ├── reconciler.py
│       ├── odoo_client.py
│       └── cli.py
└── tests/
    └── test_reconciler.py
```

## Cara pakai

```bash
python -m venv .venv
source .venv/bin/activate
pip install -e .
odoo-reconcile reconcile data/sample_invoice.csv --report
```

## Catatan keamanan

Jangan menyimpan kata sandi atau API key Odoo dalam berkas konfigurasi yang di-commit. Gunakan environment variabel.
