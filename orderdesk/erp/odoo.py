"""Odoo 19, through its JSON-2 API.

Every connection uses the API key of one Odoo user, so Odoo's own access rules
decide what the agent may do. A clerk who may only touch their own customers in
Odoo cannot touch others through the order desk either.
"""

from __future__ import annotations

import threading
import time
from datetime import date, datetime, timedelta
from decimal import Decimal
from typing import Any

import httpx

from ..domain import Address, Article, Customer, OrderLine, SalesOrder, StoredOrder
from .base import Credit, ERPDenied, ERPError, ERPUnavailable, ERPUnreachable

MASTER_DATA_SECONDS = 60


class OdooErps:
    def __init__(self, url: str, database: str, keys: dict[str, str], client: httpx.Client | None = None):
        self.url, self.database, self.keys = url.rstrip("/"), database, keys
        self.client = client or httpx.Client(timeout=30)
        self.cache: dict[tuple[str, str], tuple[float, Any]] = {}
        self.lock = threading.Lock()

    def as_user(self, login: str) -> OdooERP:
        if login not in self.keys:
            raise ERPDenied(f"{login} has no ERP access key.")
        return OdooERP(self, login)


class OdooERP:
    settle_seconds = 180  # Odoo ends a request after 120 by default (limit_time_real)

    def __init__(self, shared: OdooErps, login: str):
        self._s, self.login = shared, login

    def call(self, model: str, method: str, **arguments) -> Any:
        try:
            r = self._s.client.post(f"{self._s.url}/json/2/{model}/{method}", json=arguments, headers={
                "Authorization": f"bearer {self._s.keys[self.login]}", "X-Odoo-Database": self._s.database})
        except (httpx.ConnectError, httpx.ConnectTimeout) as exc:
            raise ERPUnreachable("The ERP cannot be reached.") from exc
        except httpx.HTTPError as exc:
            raise ERPUnavailable("The ERP did not answer.") from exc
        if r.status_code == 200:
            try:
                return r.json()
            except ValueError as exc:
                raise ERPUnavailable("The ERP sent an answer that makes no sense.") from exc
        if r.status_code in (401, 403):
            raise ERPDenied(f"The ERP does not allow {self.login} to do this.")
        if r.status_code >= 500 and "json" not in r.headers.get("content-type", ""):
            raise ERPUnavailable("The ERP is not available.")  # a proxy's error page, not Odoo's answer
        try:
            message = str(r.json().get("message") or "").strip().splitlines()[0]
        except (ValueError, IndexError, AttributeError):
            message = f"HTTP {r.status_code}"
        raise ERPError(f"The ERP refused: {message}")

    def _all(self, model: str, domain: list, fields: list[str], **more) -> list[dict]:
        return self.call(model, "search_read", domain=domain, fields=fields, **more)

    def _cached(self, name: str, load) -> Any:
        """Customers, articles and price lists change slowly. Stock, credit and orders are never cached."""
        slot = (self.login, name)
        with self._s.lock:
            hit = self._s.cache.get(slot)
        if hit and time.monotonic() - hit[0] < MASTER_DATA_SECONDS:
            return hit[1]
        value = load()
        with self._s.lock:
            self._s.cache[slot] = (time.monotonic(), value)
        return value

    # ---------- reading ----------

    def customers(self) -> list[Customer]:
        return list(self._customers()[0].values())

    def _customers(self) -> tuple[dict[str, Customer], dict[str, dict], dict[str, int], dict[int, str]]:
        """Customers by number, their raw records, address ids by code and customer numbers by partner id."""
        def load():
            companies = self._all("res.partner", [["is_company", "=", True], ["ref", "!=", False], ["parent_id", "=", False]],
                                  ["ref", "name", "vat", "email", "user_id", "property_product_pricelist"])
            children = self._all("res.partner", [["parent_id", "in", [c["id"] for c in companies]]],
                                 ["parent_id", "type", "ref", "name", "street", "zip", "city", "country_id", "email"], order="ref, id")
            countries = {c["id"]: c["code"] for c in self._all("res.country", [], ["code"])}
            logins = {u["id"]: u["login"] for u in self._all("res.users", [], ["login"])}
            customers, raw, addresses, numbers = {}, {}, {}, {}
            for c in companies:
                mine = [x for x in children if x["parent_id"][0] == c["id"]]
                places = [x for x in mine if x["type"] == "delivery" and x["ref"]]
                domains = {x["email"].rsplit("@", 1)[-1].lower() for x in [c, *mine] if x["email"]}
                customers[c["ref"]] = Customer(
                    number=c["ref"], name=c["name"], vat=c["vat"] or None, domains=sorted(domains),
                    clerk=logins.get(c["user_id"][0]) if c["user_id"] else None,
                    contacts=[x["name"] for x in mine if x["type"] == "contact" and x["name"]],
                    addresses=[Address(code=x["ref"], name=x["name"] or c["name"], street=x["street"] or "", postcode=x["zip"] or "",
                                       city=x["city"] or "", country=countries.get(x["country_id"][0], "") if x["country_id"] else "")
                               for x in places])
                raw[c["ref"]] = c
                numbers[c["id"]] = c["ref"]
                for x in places:
                    addresses[x["ref"]] = x["id"]
            return customers, raw, addresses, numbers
        return self._cached("customers", load)

    def articles(self) -> list[Article]:
        return list(self._articles()[0].values())

    def _articles(self) -> tuple[dict[str, Article], dict[str, dict], dict[int, str]]:
        """Articles by sku, their raw records and skus by product id."""
        def load():
            units = {u["id"]: u for u in self._all("uom.uom", [], ["name", "factor"])}
            rows = self._all("product.product", [["default_code", "!=", False]],
                             ["default_code", "name", "barcode", "uom_ids", "sale_ok", "list_price"])
            articles = {}
            for r in rows:
                size = {units[u]["name"].split()[0]: int(units[u]["factor"]) for u in r["uom_ids"] if u in units}
                articles[r["default_code"]] = Article(sku=r["default_code"], description=r["name"], ean=r["barcode"] or None,
                                                      pack=size.get("VE", 1), carton=size.get("Karton", 1), active=r["sale_ok"])
            return articles, {r["default_code"]: r for r in rows}, {r["id"]: r["default_code"] for r in rows}
        return self._cached("articles", load)

    def price(self, customer_number: str, sku: str, quantity: Decimal) -> Decimal:
        customer, product = self._customer(customer_number), self._product(sku)
        listed = Decimal(str(product["list_price"]))
        pricelist = customer["property_product_pricelist"]
        if not pricelist:
            return listed
        today = date.today().isoformat()
        rules = [r for r in self._cached(f"prices {pricelist[0]}", lambda: self._all(
            "product.pricelist.item", [["pricelist_id", "=", pricelist[0]]],
            ["applied_on", "product_id", "min_quantity", "compute_price", "fixed_price", "percent_price", "date_start", "date_end"]))
            if Decimal(str(r["min_quantity"])) <= quantity
            and (not r["date_start"] or r["date_start"][:10] <= today) and (not r["date_end"] or r["date_end"][:10] >= today)]
        if any(r["applied_on"] in ("1_product", "2_product_category") for r in rules):
            raise ERPError("This customer's price list has rules per category or template, which the connector does not read yet.")
        mine = [r for r in rules if r["applied_on"] == "0_product_variant" and r["product_id"] and r["product_id"][0] == product["id"]]
        rules = mine or [r for r in rules if r["applied_on"] == "3_global"]
        if not rules:
            return listed
        rule = max(rules, key=lambda r: r["min_quantity"])
        if rule["compute_price"] == "fixed":
            return Decimal(str(rule["fixed_price"]))
        if rule["compute_price"] == "percentage":
            return (listed * (100 - Decimal(str(rule["percent_price"]))) / 100).quantize(Decimal("0.0001"))
        raise ERPError(f"The price rule for {sku} uses a formula, which the connector does not read yet.")

    def stock(self, sku: str) -> Decimal:
        rows = self.call("product.product", "read", ids=[self._product(sku)["id"]], fields=["free_qty"])
        return Decimal(str(rows[0]["free_qty"]))

    def credit(self, customer_number: str, lines: list[OrderLine]) -> Credit:
        """The limit, and what counts against it: open invoices plus orders that are not invoiced yet."""
        partner = self._customer(customer_number)["id"]
        row = self.call("res.partner", "read", ids=[partner], fields=["credit", "credit_limit", "use_partner_credit_limit"])[0]
        open_orders = self._all("sale.order", [["partner_id", "=", partner], ["state", "in", ["draft", "sent", "sale"]],
                                               ["invoice_status", "!=", "invoiced"]], ["amount_untaxed"])
        used = Decimal(str(row["credit"])) + sum((Decimal(str(o["amount_untaxed"])) for o in open_orders), Decimal(0))
        return Credit(Decimal(str(row["credit_limit"])) if row["use_partner_credit_limit"] else None, used)

    def orders(self, customer_number: str, days: int = 365) -> list[StoredOrder]:
        since = (datetime.now() - timedelta(days=days)).strftime("%Y-%m-%d %H:%M:%S")
        return self._orders([["partner_id", "=", self._customer(customer_number)["id"]], ["state", "!=", "cancel"],
                             ["date_order", ">=", since]])

    def find_by_origin(self, origin: str) -> StoredOrder | None:
        found = self._orders([["origin", "=", origin], ["state", "!=", "cancel"]])
        return found[0] if found else None

    def _orders(self, domain: list) -> list[StoredOrder]:
        rows = self._all("sale.order", domain, ["name", "partner_id", "partner_shipping_id", "client_order_ref", "origin",
                                               "commitment_date", "date_order", "create_uid"], order="id")
        lines = self._all("sale.order.line", [["order_id", "in", [r["id"] for r in rows]], ["display_type", "=", False]],
                          ["order_id", "product_id", "product_uom_qty", "product_uom_id", "price_unit"], order="id") if rows else []
        _, _, addresses, numbers = self._customers()
        codes = {i: code for code, i in addresses.items()}
        skus = self._articles()[2]
        factors = self._cached("units", lambda: {u["id"]: Decimal(str(u["factor"])) for u in self._all("uom.uom", [], ["factor"])})
        logins = self._cached("logins", lambda: {u["id"]: u["login"] for u in self._all("res.users", [], ["login"])})
        out = []
        for r in rows:
            mine = []
            for x in lines:
                if x["order_id"][0] != r["id"] or not x["product_id"]:
                    continue
                factor = factors[x["product_uom_id"][0]]  # a clerk may have entered packs
                mine.append(OrderLine(sku=skus.get(x["product_id"][0], f"product {x['product_id'][0]}"),
                                      quantity=_exact(Decimal(str(x["product_uom_qty"])) * factor),
                                      unit_price=_exact(Decimal(str(x["price_unit"])) / factor)))
            out.append(StoredOrder(
                reference=r["name"], origin=r["origin"] or None, customer_number=numbers.get(r["partner_id"][0], ""),
                po_number=r["client_order_ref"] or None, created_by=logins.get(r["create_uid"][0]),
                delivery_date=_day(r["commitment_date"]), created_on=_day(r["date_order"]),
                address_code=codes.get(r["partner_shipping_id"][0]), lines=mine))
        return out

    # ---------- writing ----------

    def create_order(self, order: SalesOrder, origin: str) -> str:
        """Creates a quotation-stage order. Confirming it, which reserves stock, stays a step in Odoo."""
        customer = self._customer(order.customer_number)
        address = self._customers()[2].get(order.address_code or "")
        if address is None:
            raise ERPError("The delivery address does not exist in the ERP.")
        piece = self._cached("piece", self._piece)
        values = {
            "partner_id": customer["id"], "partner_shipping_id": address, "client_order_ref": order.po_number or False, "origin": origin,
            # noon UTC stays on the same day in every European time zone
            "commitment_date": f"{order.delivery_date.isoformat()} 12:00:00" if order.delivery_date else False,
            "order_line": [[0, 0, {"product_id": self._product(x.sku)["id"], "product_uom_id": piece, "product_uom_qty": float(x.quantity),
                                   "price_unit": float(x.unit_price), "discount": 0}] for x in order.lines],
        }
        created = self.call("sale.order", "create", vals_list=[values])
        return self.call("sale.order", "read", ids=created, fields=["name"])[0]["name"]

    def _piece(self) -> int:
        found = self._all("uom.uom", [["factor", "=", 1], ["relative_uom_id", "=", False]], ["name"], order="id", limit=1)
        if not found:
            raise ERPError("The ERP has no unit for a single piece.")
        return found[0]["id"]

    def _customer(self, number: str) -> dict:
        try:
            return self._customers()[1][number]
        except KeyError:
            raise ERPError(f"Customer {number} does not exist in the ERP.") from None

    def _product(self, sku: str) -> dict:
        try:
            return self._articles()[1][sku]
        except KeyError:
            raise ERPError(f"Article {sku} does not exist in the ERP.") from None


def _day(value: str | bool) -> date | None:
    return date.fromisoformat(value[:10]) if value else None


def _exact(number: Decimal) -> Decimal:
    """Odoo answers in floats; six decimals is more than it stores and hides their tails."""
    return number.quantize(Decimal("0.000001")).normalize()
