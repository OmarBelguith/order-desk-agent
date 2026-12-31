"""An ERP in memory, filled with the demo company. Used by tests, evals and a quick local start."""

from __future__ import annotations

import copy
import threading
from datetime import date, timedelta
from decimal import Decimal

from ..demo import catalog
from ..domain import Article, Customer, OrderLine, SalesOrder, StoredOrder
from .base import Credit, ERPDenied, ERPError


class MemoryErps:
    def __init__(self, today: date | None = None, lang: str = "de"):
        self.today = today or date.today()
        self.lock = threading.Lock()
        self.customers = {c["number"]: Customer(**{k: c[k] for k in ("number", "name", "vat", "domains", "clerk", "addresses",
                                                                   "contacts")}) for c in catalog.CUSTOMERS}
        self.raw = {c["number"]: c for c in catalog.CUSTOMERS}
        self.articles = {a["sku"]: Article(**{k: a[k] for k in ("sku", "description", "ean", "pack", "carton", "active")})
                         for a in catalog.ARTICLES}
        for a in self.articles.values():
            a.description = catalog.described(a.description, lang)
        self.list_price = {a["sku"]: a["list_price"] for a in catalog.ARTICLES}
        self.stock = {a["sku"]: a["stock"] for a in catalog.ARTICLES}
        self.users = {u["login"]: u for u in [*catalog.CLERKS, catalog.READER]}
        self.stored: list[StoredOrder] = []
        for c in catalog.CUSTOMERS:  # one past order per customer carries the usual quantities
            self.stored.append(StoredOrder(
                reference=f"S{len(self.stored) + 1:05d}", customer_number=c["number"], po_number=f"ALT-{c['number']}",
                created_by=c["clerk"], created_on=self.today - timedelta(days=60),
                lines=[OrderLine(sku=s, quantity=Decimal(q), unit_price=self._price(c["number"], s)) for s, q in c["usual"].items()]))

    def copy(self) -> MemoryErps:
        """The same company with its own order book."""
        twin = copy.copy(self)
        twin.lock, twin.stored = threading.Lock(), list(self.stored)
        return twin

    def _price(self, customer_number: str, sku: str) -> Decimal:
        return self.raw[customer_number]["agreed"].get(sku, self.list_price[sku])

    def as_user(self, login: str) -> MemoryERP:
        if login not in self.users:
            raise ERPDenied(f"{login} has no ERP account.")
        return MemoryERP(self, login)


class MemoryERP:
    settle_seconds = 180

    def __init__(self, shared: MemoryErps, login: str):
        self._s, self.login = shared, login

    def customers(self) -> list[Customer]:
        return list(self._s.customers.values())

    def articles(self) -> list[Article]:
        return list(self._s.articles.values())

    def price(self, customer_number: str, sku: str, quantity: Decimal) -> Decimal:
        return self._s._price(customer_number, sku)

    def stock(self, sku: str) -> Decimal:
        return self._s.stock[sku]

    def credit(self, customer_number: str, lines: list[OrderLine]) -> Credit:
        raw = self._s.raw[customer_number]
        cutoff = self._s.today - timedelta(days=30)
        fresh = [o for o in self._s.stored if o.customer_number == customer_number and o.created_on >= cutoff]
        return Credit(raw["credit_limit"], raw["open_balance"] + sum((o.total() for o in fresh), Decimal(0)))

    def orders(self, customer_number: str, days: int = 365) -> list[StoredOrder]:
        cutoff = self._s.today - timedelta(days=days)
        return [o for o in self._s.stored if o.customer_number == customer_number and o.created_on >= cutoff]

    def find_by_origin(self, origin: str) -> StoredOrder | None:
        return next((o for o in self._s.stored if o.origin == origin), None)

    def create_order(self, order: SalesOrder, origin: str) -> str:
        role = self._s.users[self.login]["role"]
        customer = self._s.customers.get(order.customer_number)
        if customer is None:
            raise ERPError("The customer does not exist in the ERP.")
        if role in {"auditor", "reader"} or (role == "clerk" and customer.clerk != self.login):
            raise ERPDenied(f"{self.login} may not create orders for {customer.name}.")
        with self._s.lock:
            reference = f"S{len(self._s.stored) + 1:05d}"
            self._s.stored.append(StoredOrder(**order.model_dump(), reference=reference, origin=origin,
                                              created_by=self.login, created_on=self._s.today))
        return reference
