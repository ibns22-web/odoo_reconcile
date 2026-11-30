"""Pencatat nomor faktur yang sudah diproses untuk mencegah duplikasi (idempotency)."""

import json
import os
import tempfile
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
            data = json.loads(self.store_path.read_text(encoding="utf-8"))
            if not isinstance(data, dict):
                raise ValueError(
                    f"Format idempotency store tidak valid (harus JSON object): {self.store_path}"
                )
            self._processed = data
        else:
            self._processed = {}

    def _save(self) -> None:
        self.store_path.parent.mkdir(parents=True, exist_ok=True)
        payload = json.dumps(self._processed, indent=2, ensure_ascii=False)
        tmp_path = None
        try:
            with tempfile.NamedTemporaryFile(
                mode="w",
                encoding="utf-8",
                dir=self.store_path.parent,
                prefix=f".{self.store_path.name}.",
                suffix=".tmp",
                delete=False,
            ) as tmp:
                tmp_path = tmp.name
                tmp.write(payload)
                tmp.flush()
                os.fsync(tmp.fileno())
            os.replace(tmp_path, self.store_path)
        except Exception:
            if tmp_path and os.path.exists(tmp_path):
                os.unlink(tmp_path)
            raise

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
