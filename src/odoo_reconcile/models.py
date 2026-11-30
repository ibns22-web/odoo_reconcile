from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal
from typing import List, Optional


@dataclass
class InvoiceLine:
    sku: str
    description: str
    quantity: Decimal
    unit_price: Decimal
    line_total: Decimal

    @property
    def calculated_total(self) -> Decimal:
        return self.quantity * self.unit_price


@dataclass
class SupplierInvoice:
    invoice_number: str
    supplier_name: str
    invoice_date: date
    due_date: Optional[date]
    total_amount: Decimal
    currency: str = "IDR"
    lines: List[InvoiceLine] = field(default_factory=list)
    source_file: str = ""
    po_number: Optional[str] = None


@dataclass
class ReconciliationIssue:
    severity: str
    code: str
    message: str
    line_reference: Optional[str] = None


@dataclass
class ReconciliationResult:
    invoice: SupplierInvoice
    matched: bool
    issues: List[ReconciliationIssue] = field(default_factory=list)
    matched_purchase_orders: List[str] = field(default_factory=list)
    odoo_ready: bool = False

    def add_issue(self, severity, code, message, line_reference=None):
        self.issues.append(ReconciliationIssue(
            severity=severity, code=code, message=message,
            line_reference=line_reference,
        ))
        if severity == "error":
            self.matched = False
            self.odoo_ready = False
