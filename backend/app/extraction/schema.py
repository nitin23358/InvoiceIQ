"""Canonical extraction schema shared by the heuristic and LLM extractors."""
from __future__ import annotations

from dataclasses import asdict, dataclass, field
from typing import Any

HEADER_FIELDS = [
    "vendor_name",
    "vendor_tax_id",
    "vendor_address",
    "buyer_name",
    "invoice_number",
    "invoice_date",
    "due_date",
    "po_number",
    "currency",
    "subtotal",
    "discount",
    "shipping",
    "tax_amount",
    "total_amount",
    "payment_terms",
    "bank_account",
    "bank_ifsc",
]
AMOUNT_FIELDS = {"subtotal", "discount", "shipping", "tax_amount", "total_amount"}
DATE_FIELDS = {"invoice_date", "due_date"}
REQUIRED_FIELDS = ["vendor_name", "invoice_number", "invoice_date", "total_amount", "currency"]


@dataclass
class FieldValue:
    value: Any = None  # normalised: str for text, ISO str for dates, decimal str for amounts
    raw: str | None = None
    score: float = 0.0  # deterministic evidence score 0..1 (NOT an LLM self-reported probability)
    evidence: dict | None = None
    method: str = "heuristic"
    note: str | None = None

    @property
    def present(self) -> bool:
        return self.value not in (None, "")

    @property
    def confidence(self) -> str:
        if not self.present:
            return "MISSING"
        if self.score >= 0.85:
            return "HIGH"
        if self.score >= 0.6:
            return "MEDIUM"
        return "LOW"

    def to_dict(self) -> dict:
        d = asdict(self)
        d["confidence"] = self.confidence
        return d


@dataclass
class LineItem:
    description: str
    item_code: str | None = None
    quantity: str | None = None
    unit_price: str | None = None
    tax_rate: str | None = None
    amount: str | None = None
    evidence: dict | None = None

    def to_dict(self) -> dict:
        return asdict(self)


@dataclass
class ExtractionResult:
    fields: dict[str, FieldValue] = field(default_factory=dict)
    lines: list[LineItem] = field(default_factory=list)
    method: str = "heuristic"
    warnings: list[str] = field(default_factory=list)
    meta: dict = field(default_factory=dict)

    def get(self, name: str) -> FieldValue:
        return self.fields.get(name) or FieldValue(method=self.method)

    def value(self, name: str):
        return self.get(name).value

    def to_dict(self) -> dict:
        return {
            "method": self.method,
            "fields": {k: v.to_dict() for k, v in self.fields.items()},
            "lines": [ln.to_dict() for ln in self.lines],
            "warnings": self.warnings,
            "meta": self.meta,
        }
