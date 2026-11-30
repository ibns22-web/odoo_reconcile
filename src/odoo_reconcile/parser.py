"""Parsir file nota supplier. Saat ini mendukung CSV dan ekstraksi gambar via NVIDIA NIM Vision."""

import base64
import json
import mimetypes
import re
from datetime import datetime
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Optional

try:
    import requests
except ImportError:  # pragma: no cover
    requests = None

from .models import InvoiceLine, SupplierInvoice


def _parse_date(value):
    if not value:
        raise ValueError("Tanggal tidak boleh kosong")
    for fmt in ("%Y-%m-%d", "%d/%m/%Y", "%d-%m-%Y"):
        try:
            return datetime.strptime(value.strip(), fmt).date()
        except ValueError:
            continue
    raise ValueError(f"Format tanggal tidak dikenali: {value}")


_DOT_THOUSANDS_RE = re.compile(r"^-?[1-9]\d{0,2}(\.\d{3})+$")
_COMMA_THOUSANDS_RE = re.compile(r"^-?[1-9]\d{0,2}(,\d{3})+$")


def _parse_decimal(value):
    if value is None:
        return Decimal("0")
    try:
        text = re.sub(r"[^0-9.,-]", "", str(value).strip())
        if not text:
            return Decimal("0")
        has_dot = "." in text
        has_comma = "," in text
        if has_dot and has_comma:
            if text.rfind(",") > text.rfind("."):
                # Format Indonesia: titik pemisah ribuan, koma desimal (1.250.000,50)
                text = text.replace(".", "").replace(",", ".")
            else:
                # Format US/Inggris: koma pemisah ribuan, titik desimal (1,250,000.50)
                text = text.replace(",", "")
        elif has_comma:
            if _COMMA_THOUSANDS_RE.fullmatch(text):
                text = text.replace(",", "")
            else:
                # Koma sebagai pemisah desimal (1250,50)
                text = text.replace(",", ".")
        elif has_dot and _DOT_THOUSANDS_RE.fullmatch(text):
            # Ribuan bertitik tanpa desimal (1.250.000)
            text = text.replace(".", "")
        return Decimal(text)
    except (InvalidOperation, ValueError):
        return Decimal("0")


def parse_csv_invoice(path):
    import csv

    p = Path(path)
    if not p.exists():
        raise FileNotFoundError(f"File tidak ditemukan: {path}")

    rows = []
    with p.open(newline="", encoding="utf-8") as f:
        reader = csv.DictReader(f)
        reader.fieldnames = [(h or "").strip().lower() for h in reader.fieldnames or []]
        for row in reader:
            rows.append({(k or "").strip().lower(): v for k, v in row.items()})

    if not rows:
        raise ValueError("File CSV kosong atau tidak ada baris data")

    first = rows[0]

    invoice_number = first.get("invoice_number", first.get("no_faktur", "UNKNOWN")).strip()
    supplier_name = first.get("supplier_name", first.get("nama_supplier", "UNKNOWN")).strip()
    invoice_date = _parse_date(first.get("invoice_date", first.get("tanggal", "")))
    due_date_raw = first.get("due_date", first.get("tanggal_jatuh_tempo", ""))
    due_date = _parse_date(due_date_raw) if due_date_raw else None
    total_amount = _parse_decimal(first.get("total_amount", first.get("total", "0")))
    currency = first.get("currency", "IDR").strip() or "IDR"
    po_number = (first.get("po_number") or first.get("no_po") or "").strip() or None

    lines = []
    for row in rows:
        lines.append(InvoiceLine(
            sku=(row.get("sku") or row.get("kode_barang") or "").strip(),
            description=(row.get("description") or row.get("deskripsi") or "").strip(),
            quantity=_parse_decimal(row.get("quantity", row.get("qty", "0"))),
            unit_price=_parse_decimal(row.get("unit_price", row.get("harga_satuan", "0"))),
            line_total=_parse_decimal(row.get("line_total", row.get("total_baris", "0"))),
        ))

    return SupplierInvoice(
        invoice_number=invoice_number,
        supplier_name=supplier_name,
        invoice_date=invoice_date,
        due_date=due_date,
        total_amount=total_amount,
        currency=currency,
        lines=lines,
        source_file=str(p),
        po_number=po_number,
    )


def extract_invoice_from_image(image_path: str, api_key: Optional[str] = None) -> Optional[SupplierInvoice]:
    """Ekstrak data nota supplier dari gambar via NVIDIA NIM Vision API.

    Membutuhkan environment variabel NVIDIA_API_KEY atau parameter api_key.
    Jika requests tidak tersedia atau API key kosong, mengembalikan None
    (graceful degradation agar CLI tetap bisa berjalan untuk CSV).
    """
    if api_key is None:
        import os
        api_key = os.getenv("NVIDIA_API_KEY", "")

    if not api_key:
        return None

    if requests is None:
        return None

    p = Path(image_path)
    if not p.exists():
        return None

    mime_type, _ = mimetypes.guess_type(str(p))
    if not mime_type or not mime_type.startswith("image/"):
        return None

    b64 = base64.b64encode(p.read_bytes()).decode("utf-8")
    data_url = f"data:{mime_type};base64,{b64}"

    prompt = (
        "Ekstrak data faktur supplier dari gambar ini. Kembalikan hasil dalam format JSON "
        "dengan kunci: invoice_number, supplier_name, invoice_date (YYYY-MM-DD), "
        "due_date (YYYY-MM-DD atau null), total_amount, currency, dan lines (array dengan "
        "sku, description, quantity, unit_price, line_total)."
    )

    try:
        resp = requests.post(
            "https://integrate.api.nvidia.com/v1/chat/completions",
            headers={
                "Authorization": f"Bearer {api_key}",
                "Content-Type": "application/json",
                "Accept": "application/json",
            },
            json={
                "model": "meta/llama-3.2-90b-vision-instruct",
                "messages": [
                    {
                        "role": "user",
                        "content": [
                            {"type": "text", "text": prompt},
                            {"type": "image_url", "image_url": {"url": data_url}},
                        ],
                    }
                ],
                "temperature": 0.2,
                "max_tokens": 1024,
            },
            timeout=60,
        )
        resp.raise_for_status()
        data = resp.json()
    except Exception:
        return None

    try:
        content = data["choices"][0]["message"]["content"]
        # Coba ambil blok JSON dari respons (bisa diwakili dalam markdown code block)
        json_text = content.strip()
        if json_text.startswith("```"):
            json_text = json_text.split("```")[1]
            if json_text.startswith("json"):
                json_text = json_text[4:]
            json_text = json_text.split("```")[0]
        parsed = json.loads(json_text)
    except (KeyError, IndexError, json.JSONDecodeError):
        return None

    try:
        lines = []
        for l in parsed.get("lines", []):
            lines.append(InvoiceLine(
                sku=str(l.get("sku", "")).strip(),
                description=str(l.get("description", "")).strip(),
                quantity=_parse_decimal(l.get("quantity", 0)),
                unit_price=_parse_decimal(l.get("unit_price", 0)),
                line_total=_parse_decimal(l.get("line_total", 0)),
            ))

        po_raw = parsed.get("po_number")
        po_number = str(po_raw).strip() if po_raw else None

        return SupplierInvoice(
            invoice_number=str(parsed.get("invoice_number", "UNKNOWN")).strip(),
            supplier_name=str(parsed.get("supplier_name", "UNKNOWN")).strip(),
            invoice_date=_parse_date(str(parsed.get("invoice_date", ""))),
            due_date=_parse_date(parsed["due_date"]) if parsed.get("due_date") else None,
            total_amount=_parse_decimal(parsed.get("total_amount", 0)),
            currency=str(parsed.get("currency", "IDR")).strip() or "IDR",
            lines=lines,
            source_file=str(p),
            po_number=po_number,
        )
    except (ValueError, KeyError, TypeError):
        return None

