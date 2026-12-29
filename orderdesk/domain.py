"""The shapes that move through the pipeline."""

from __future__ import annotations

from datetime import date
from decimal import Decimal
from enum import StrEnum
from typing import Literal

from pydantic import BaseModel, Field

# ---------- what the model returns: text copied from the document, nothing computed ----------

class ReadAddress(BaseModel):
    name: str | None = None
    street: str | None = None
    postcode: str | None = None
    city: str | None = None
    country: str | None = None


class ReadLine(BaseModel):
    position: str | None = None
    customer_article: str | None = None
    supplier_article: str | None = None
    ean: str | None = None
    description: str | None = None
    quantity: str | None = None
    unit: str | None = None
    unit_price: str | None = None
    price_basis: str | None = None
    line_total: str | None = None
    delivery_date: str | None = None
    unsure: list[str] = Field(default_factory=list)


class ReadOrder(BaseModel):
    kind: Literal["order", "order_change", "cancellation", "quote_request", "other"]
    several_orders: bool = False
    decimal_style: Literal["comma", "point", "unknown"] = "unknown"
    customer_name: str | None = None
    customer_number: str | None = None
    vat_id: str | None = None
    po_number: str | None = None
    order_date: str | None = None
    delivery_date: str | None = None
    delivery_address: ReadAddress | None = None
    currency: str | None = None
    order_total: str | None = None
    special_instructions: list[str] = Field(default_factory=list)
    lines: list[ReadLine] = Field(default_factory=list)
    unsure: list[str] = Field(default_factory=list)


# ---------- master data and sales orders, as the ERP connectors return them ----------

class Address(BaseModel):
    code: str
    name: str
    street: str
    postcode: str
    city: str
    country: str


class Customer(BaseModel):
    number: str
    name: str
    vat: str | None = None
    domains: list[str] = Field(default_factory=list)
    clerk: str | None = None
    addresses: list[Address] = Field(default_factory=list)
    contacts: list[str] = Field(default_factory=list)


class Article(BaseModel):
    sku: str
    description: str
    ean: str | None = None
    pack: int = 1
    carton: int = 1
    active: bool = True


class OrderLine(BaseModel):
    sku: str
    quantity: Decimal  # always in pieces
    unit_price: Decimal  # always per piece


class SalesOrder(BaseModel):
    """A sales order as it stands, or would stand, in the ERP."""

    customer_number: str
    po_number: str | None = None
    delivery_date: date | None = None
    address_code: str | None = None
    lines: list[OrderLine] = Field(default_factory=list)

    def total(self) -> Decimal:
        return sum((line.quantity * line.unit_price for line in self.lines), Decimal(0))


class StoredOrder(SalesOrder):
    reference: str
    origin: str | None = None
    created_by: str | None = None
    created_on: date | None = None


# ---------- what matching and checking produce ----------

class Severity(StrEnum):
    BLOCK = "block"  # a person has to look before anything is written
    NOTE = "note"  # recorded and shown, does not stop the order


class Flag(BaseModel):
    code: str
    severity: Severity
    message: str
    line: int | None = None  # index into the lines; None means the whole order


class DraftLine(BaseModel):
    source: ReadLine
    sku: str | None = None
    article: str | None = None
    matched_by: str | None = None
    candidates: list[str] = Field(default_factory=list)
    quantity: Decimal | None = None
    unit_factor: int | None = None
    asked_price: Decimal | None = None  # per piece, from the customer's document
    price_step: Decimal | None = None  # the smallest step the printed price can show, per piece
    agreed_price: Decimal | None = None  # per piece, from the ERP
    delivery_date: date | None = None


class Draft(BaseModel):
    customer_number: str | None = None
    customer_name: str | None = None
    customer_matched_by: str | None = None
    po_number: str | None = None
    delivery_date: date | None = None
    address_code: str | None = None
    lines: list[DraftLine] = Field(default_factory=list)
    flags: list[Flag] = Field(default_factory=list)

    @property
    def clean(self) -> bool:
        return not any(f.severity is Severity.BLOCK for f in self.flags)

    def flag(self, code: str, message: str, line: int | None = None, severity: Severity = Severity.BLOCK) -> None:
        self.flags.append(Flag(code=code, message=message, line=line, severity=severity))

    def to_sales_order(self) -> SalesOrder:
        """The order to write. Refuses anything incomplete instead of guessing."""
        if self.customer_number is None:
            raise ValueError("the customer is not known")
        if not self.lines:
            raise ValueError("the order has no lines")
        lines = []
        for i, line in enumerate(self.lines, 1):
            if line.sku is None or line.quantity is None or line.agreed_price is None:
                raise ValueError(f"line {i} is incomplete")
            lines.append(OrderLine(sku=line.sku, quantity=line.quantity, unit_price=line.agreed_price))
        return SalesOrder(customer_number=self.customer_number, po_number=self.po_number,
                          delivery_date=self.delivery_date, address_code=self.address_code, lines=lines)
