"""Klien REST API Odoo untuk pengiriman Draft Vendor Bill dengan idempotency key."""

import os
from typing import Any, Dict, Optional

try:
    import requests
except ImportError:  # pragma: no cover
    requests = None


class OdooRestClient:
    def __init__(self, base_url: str, api_key: Optional[str] = None):
        self.base_url = base_url.rstrip("/")
        self.api_key = api_key or os.getenv("ODOO_API_KEY", "")
        self.session = requests.Session() if requests else None
        if self.session:
            self.session.headers.update(
                {
                    "Authorization": f"Bearer {self.api_key}",
                    "Content-Type": "application/json",
                    "Accept": "application/json",
                }
            )

    def create_draft_vendor_bill(
        self,
        invoice_data: Dict[str, Any],
        idempotency_key: str,
    ) -> Dict[str, Any]:
        """Kirim Draft Vendor Bill ke Odoo dengan header Idempotency-Key.

        Mengembalikan respons JSON dari server Odoo.
        """
        if self.session is None:
            raise RuntimeError("requests tidak tersedia di lingkungan ini")

        headers = {"Idempotency-Key": idempotency_key}
        url = f"{self.base_url}/api/v1/vendor-bills/draft"
        resp = self.session.post(url, json=invoice_data, headers=headers, timeout=30)
        resp.raise_for_status()
        return resp.json()

    def mark_needs_human_approval(
        self,
        vendor_bill_id: str,
        reason: str,
    ) -> Dict[str, Any]:
        """Tandai vendor bill sebagai NEED_HUMAN_APPROVAL karena selisih data."""
        if self.session is None:
            raise RuntimeError("requests tidak tersedia di lingkungan ini")

        if not vendor_bill_id or not str(vendor_bill_id).strip():
            raise ValueError("vendor_bill_id tidak boleh kosong")

        url = f"{self.base_url}/api/v1/vendor-bills/{vendor_bill_id}/status"
        resp = self.session.post(
            url,
            json={"status": "NEED_HUMAN_APPROVAL", "reason": reason},
            timeout=30,
        )
        resp.raise_for_status()
        return resp.json()
