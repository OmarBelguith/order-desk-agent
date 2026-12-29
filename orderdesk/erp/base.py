"""What the order desk needs from an ERP. Every connector implements this and nothing more."""

from __future__ import annotations

from decimal import Decimal
from typing import Protocol

from ..domain import Article, Customer, SalesOrder, StoredOrder


class ERPError(RuntimeError):
    """The ERP refused or failed. The message is safe to show to a clerk."""


class ERPDenied(ERPError):
    """The person the agent acts for may not do this."""


class ERPUnavailable(ERPError):
    """No usable answer. After a write, this means the outcome is unknown."""


class ERP(Protocol):
    """One connection, opened with one person's own credentials."""

    login: str

    # reading
    def customers(self) -> list[Customer]: ...
    def articles(self) -> list[Article]: ...
    def price(self, customer_number: str, sku: str, quantity: Decimal) -> Decimal: ...
    def stock(self, sku: str) -> Decimal: ...
    def credit(self, customer_number: str) -> tuple[Decimal | None, Decimal]: ...  # limit (None: no limit), in use
    def orders(self, customer_number: str, days: int = 365) -> list[StoredOrder]: ...
    def find_by_origin(self, origin: str) -> StoredOrder | None: ...

    # writing
    def create_order(self, order: SalesOrder, origin: str) -> str: ...


class Erps(Protocol):
    """Opens a connection as a given person. There is no shared service account to fall back to."""

    def as_user(self, login: str) -> ERP: ...
