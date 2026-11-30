# odoo-reconcile

CLI tool berbasis Python untuk mengotomatiskan rekonsiliasi faktur/nota supplier (*2-way PO matching*) dengan validasi aritmatika presisi `Decimal`, proteksi idempotensi, dan pengiriman otomatis **Draft Vendor Bill** ke **Odoo 18** melalui REST API modul [`ibns-smart-ops`](https://github.com/ibns22-web/ibns-smart-ops).

---

## Fitur Utama

1. **Parsing Angka & Mata Uang Multi-Format Berbasis `Decimal`**
   - Mendukung format angka Indonesia (`Rp 1.250.000`, `1.250.000,50`), internasional/US (`IDR 46,500.00`, `$1,200.00`, `1,250,000`), serta nilai negatif menggunakan `decimal.Decimal` agar bebas dari galat *floating-point*.
   - Mendukung input file **CSV** (dengan alias header Bahasa Inggris & Bahasa Indonesia seperti `invoice_number`/`no_faktur`, `supplier_name`/`nama_supplier`, `po_number`/`no_po`, `sku`/`kode_barang`, dll.) serta ekstraksi gambar faktur (`.png`, `.jpg`, `.jpeg`, `.webp`) opsional melalui NVIDIA NIM Vision API (`NVIDIA_API_KEY`).

2. **2-Way PO Matching dengan Toleransi Selisih & Status `NEED_HUMAN_APPROVAL`**
   - Memvalidasi aritmatika tiap baris (`line_total` vs `quantity * unit_price`) dalam batas `--tolerance` (default `0.01`).
   - Mencocokkan supplier dan memilih Purchase Order (PO) terbaik dari file JSON (`--po-file`) berdasarkan nomor PO (`po_number`) atau selisih `total_amount` terkecil dan kecocokan SKU.
   - Mengklasifikasikan hasil rekonsiliasi ke tiga status:
     - `SIAP ODOO` (`odoo_ready = True`): faktur cocok dengan PO dan bebas selisih.
     - `NEED_HUMAN_APPROVAL` (`matched = True`, `odoo_ready = False`): faktur cocok dengan PO tanpa error fatal, tetapi terdapat peringatan selisih harga (`price_mismatch`), kuantitas (`quantity_mismatch`), total (`amount_mismatch`), atau baris PO yang belum ditagih (`line_not_in_invoice`).
     - `DITOLAK / PERLU PERBAIKAN` (`matched = False`): terdapat error validasi (`no_matching_po`, `line_total_mismatch`, `line_not_in_po`, `duplicate_invoice`) atau kegagalan integrasi Odoo.

3. **Proteksi Idempotensi (`vendor::invoice_number`)**
   - Menggunakan kunci komposit `<supplier_name_lowercase>::<invoice_number>` sehingga nomor faktur yang sama dari supplier berbeda tetap valid, sementara pengiriman ganda dari supplier yang sama ditolak (`duplicate_invoice`).
   - State disimpan di file JSON lokal (default: `data/processed_invoices.json`, dapat diubah lewat `--idempotency-store`) menggunakan *atomic write* (`tempfile` + `os.fsync` + `os.replace`).
   - Kegagalan `no_matching_po` maupun error jaringan Odoo (`odoo_submit_error`, `odoo_mark_error`) **tidak** mengunci idempotency store sehingga faktur dapat diproses ulang setelah PO diperbarui atau koneksi pulih.

4. **Pembuatan Draft Vendor Bill Otomatis di Odoo 18**
   - Saat dijalankan dengan `--submit` dan `--odoo-url`, faktur yang valid (`matched = True`) otomatis dikirim ke Odoo 18 sebagai **Draft Vendor Bill**. Jika terdapat selisih/peringatan, bill tersebut langsung ditandai `NEED_HUMAN_APPROVAL` beserta alasan selisihnya.

---

## Alur Integrasi REST API Odoo 18 (`ibns-smart-ops`)

`odoo-reconcile` berkomunikasi dengan backend Odoo 18 yang menggunakan modul [`ibns-smart-ops`](https://github.com/ibns22-web/ibns-smart-ops) melalui `OdooRestClient` (`src/odoo_reconcile/odoo_client.py`):

1. **Header Autentikasi & Request**
   - Setiap request mengirim header:
     - `Authorization: Bearer <ODOO_API_KEY>` (dibaca dari environment variable `ODOO_API_KEY`)
     - `Content-Type: application/json`
     - `Accept: application/json`

2. **Pembuatan Draft Vendor Bill**
   - **Endpoint**: `POST /api/v1/vendor-bills/draft`
   - **Header Tambahan**: `Idempotency-Key: <vendor::invoice_number>`
   - **Payload JSON**: `vendor_name`, `invoice_number`, `invoice_date`, `due_date`, `currency`, dan daftar `items` (`sku`, `description`, `quantity`, `unit_price`).
   - Mengembalikan ID vendor bill (`vendor_bill_id` atau `id`) dari Odoo.

3. **Penandaan Status Persetujuan Manual (Jika Ada Selisih)**
   - Dipanggil otomatis setelah draft dibuat apabila `odoo_ready == False` (status `NEED_HUMAN_APPROVAL`).
   - **Endpoint**: `POST /api/v1/vendor-bills/<id>/status`
   - **Payload JSON**: `{"status": "NEED_HUMAN_APPROVAL", "reason": "<ringkasan isu/selisih>"}`
   - Pada idempotency store lokal, faktur tanpa isu dicatat dengan status `"approved"`, sedangkan faktur dengan selisih dicatat sebagai `"needs_review"`.

---

## Struktur Direktori

```text
odoo_reconcile/
├── .gitignore
├── config.example.yaml
├── pyproject.toml
├── README.md
├── samples/
│   ├── purchase_orders.json
│   └── sample_invoice.csv
├── src/
│   └── odoo_reconcile/
│       ├── __init__.py
│       ├── cli.py
│       ├── idempotency.py
│       ├── matcher.py
│       ├── models.py
│       ├── odoo_client.py
│       ├── parser.py
│       └── reconciler.py
└── tests/
    └── test_reconciler.py
```

> **Catatan**: Direktori `data/processed_invoices.json` dibuat otomatis saat runtime untuk menyimpan state idempotensi lokal dan diabaikan oleh `.gitignore`.

---

## Instalasi

Pastikan Python `>= 3.9` sudah terpasang.

### Windows (PowerShell)

```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -e .
```

### Linux / macOS (bash / zsh)

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -e .
```

*(Opsional)* Untuk menjalankan unit test, pastikan `pytest` terpasang di environment aktif (`pip install pytest`).

---

## Cara Penggunaan

### 1. Mode Simulasi Lokal (Tanpa Mengirim ke Odoo)

Menjalankan rekonsiliasi terhadap contoh faktur dan PO di folder `samples/` lengkap dengan ringkasan laporan (`--report`):

**Windows (PowerShell) & Linux / macOS:**

```bash
odoo-reconcile reconcile samples/sample_invoice.csv --po-file samples/purchase_orders.json --report
```

Anda juga dapat memproses satu direktori berisi banyak file faktur sekaligus:

```bash
odoo-reconcile reconcile path/ke/folder_nota --po-file samples/purchase_orders.json --tolerance 0.01 --report
```

### 2. Mode Kirim Langsung ke Odoo 18 (`--submit`)

Setel `ODOO_API_KEY` terlebih dahulu di environment variable, lalu jalankan perintah dengan `--odoo-url` dan `--submit`:

**Windows (PowerShell):**

```powershell
$env:ODOO_API_KEY = "your-odoo-api-key"
odoo-reconcile reconcile samples/sample_invoice.csv --po-file samples/purchase_orders.json --odoo-url http://localhost:8069 --submit --report
```

**Linux / macOS:**

```bash
export ODOO_API_KEY="your-odoo-api-key"
odoo-reconcile reconcile samples/sample_invoice.csv --po-file samples/purchase_orders.json --odoo-url http://localhost:8069 --submit --report
```

Opsi CLI lain yang tersedia:
- `--tolerance <nilai>`: batas toleransi selisih jumlah dalam `Decimal` (default `0.01`).
- `--idempotency-store <path>`: path file JSON penyimpanan state idempotensi (default `data/processed_invoices.json`).

---

## Menjalankan Unit Test

Seluruh unit test (parser multi-format, validasi aritmatika baris, seleksi multi-PO, idempotency store, CLI, dan simulasi API Odoo) berada di [tests/test_reconciler.py](tests/test_reconciler.py).

**Linux / macOS (dan Windows setelah `pip install -e .`):**

```bash
pytest -v
```

**Windows (PowerShell) tanpa instalasi editable / memakai `PYTHONPATH`:**

```powershell
$env:PYTHONPATH = "src;.venv\lib\python3.14\site-packages"
python -m pytest -v
```

---

## Catatan Keamanan

- **Jangan pernah** menuliskan `ODOO_API_KEY`, `NVIDIA_API_KEY`, kata sandi, atau kredensial produksi ke dalam repositori Git maupun file konfigurasi yang di-commit.
- File `.env` sudah masuk dalam `.gitignore`; simpan seluruh rahasia API hanya di environment variable sistem atau file `.env` lokal yang tidak dilacak Git.
- CLI sengaja **tidak** menyediakan argumen `--odoo-api-key` di baris perintah agar token tidak tercatat di riwayat shell (*command history*) atau daftar proses sistem—gunakan `ODOO_API_KEY` melalui environment variable.
