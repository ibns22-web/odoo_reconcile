"""Pencatat nomor faktur yang sudah diproses untuk mencegah duplikasi (idempotency)."""

import json
from pathlib import Path
from typing import Optional


class IdempotencyStore:
    """Menyimpan daftar nomor faktur yang telah diproses dalam file JSON."""

    def __init__(self, store_path: str):
        self.store_path = Path(store_path)
        self._processed: dict = {}
        self._load()

    def _load(self) -> None:
        if self.store_path.exists():
            try:
                self._processed = json.loads(self.store_path.read_text(encoding="utf-8"))
            except (json.JSONDecodeError, OSError):
                self._processed = {}
        else:
            self._processed = {}

    def _save(self) -> None:
        self.store_path.parent.mkdir(parents=True, exist_ok=True)
        self.store_path.write_text(
            json.dumps(self._processed, indent=2, ensure_ascii=False),
            encoding="utf-8",
        )

    def is_processed(self, invoice_number: str) -> bool:
        return invoice_number in self._processed

    def mark_processed(
        self,
        invoice_number: str,
        po_number: Optional[str] = None,
        status: str = "processed",
    ) -> None:
        self._processed[invoice_number] = {
            "po_number": po_number,
            "status": status,
        }
        self._save()

    def get(self, invoice_number: str) -> Optional[dict]:
        return self._processed.get(invoice_number)
