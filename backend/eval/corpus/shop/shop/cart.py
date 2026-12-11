"""Cart totals: line discounts, then tax on the discounted subtotal."""

from dataclasses import dataclass, field

from .discounts import apply_percent, bulk_percent
from .tax import tax_cents


@dataclass
class Line:
    sku: str
    qty: int
    unit_cents: int

    @property
    def line_cents(self) -> int:
        return apply_percent(self.qty * self.unit_cents, bulk_percent(self.qty))


@dataclass
class Cart:
    tax_bp: int = 1000
    lines: list[Line] = field(default_factory=list)

    def add(self, sku: str, qty: int, unit_cents: int) -> None:
        if qty <= 0:
            raise ValueError("qty must be positive")
        self.lines.append(Line(sku, qty, unit_cents))

    def subtotal(self) -> int:
        return sum(line.line_cents for line in self.lines)

    def total(self) -> int:
        sub = self.subtotal()
        return sub + tax_cents(sub, self.tax_bp)
