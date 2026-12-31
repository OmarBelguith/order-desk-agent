"""SAP S/4HANA, through its released OData V2 services.

Every connection signs in as one SAP user, so SAP's own authorisations decide
what the agent may do. Prices are never sent. SAP works them out, the connector
compares them with what was agreed, and it writes nothing when they differ.
"""

from __future__ import annotations

import re
import threading
import time
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from typing import Any

import httpx
from pydantic import BaseModel, ConfigDict

from ..domain import Address, Article, Customer, OrderLine, SalesOrder, StoredOrder
from .base import Credit, ERPDenied, ERPError, ERPUnavailable, ERPUnreachable

MASTER_DATA_SECONDS = 60
PAGE = 200
# Carries the origin mark. SAP has fields for another system's document number, but lets nobody write them through this service.
MARK = "PurchaseOrderByShipToParty"
NUMBER_FIRST = {"FR", "GB", "IE", "LU", "US"}  # "8 Canal Street" and not "Canal Street 8"

ORDERS = "API_SALES_ORDER_SRV"
SIMULATION = "API_SALES_ORDER_SIMULATION_SRV"
PARTNERS = "API_BUSINESS_PARTNER"
PRODUCTS = "API_PRODUCT_SRV"
STOCK = "API_MATERIAL_STOCK_SRV"


class SapUser(BaseModel):
    model_config = ConfigDict(extra="forbid")

    user: str
    password: str = ""  # empty where the headers below sign in, as on SAP's public sandbox
    personnel: str | None = None  # the number that marks this person as the sales employee of a customer


class SapSettings(BaseModel):
    """What differs from one SAP system to the next. The codes are the English ones, because the connector signs on in English."""

    model_config = ConfigDict(extra="forbid")

    url: str
    sales_organization: str
    distribution_channel: str
    division: str
    order_type: str = "OR"
    currency: str = "EUR"
    piece_unit: str = "PC"
    pack_unit: str = "PAC"
    carton_unit: str = "CAR"
    sales_employee_function: str = "VE"
    plant: str | None = None  # None counts the stock of every plant
    language: str = "DE"  # of the article descriptions
    headers: dict[str, str] = {}  # for a gateway in front of SAP, for example {"APIKey": "..."}
    users: dict[str, SapUser]


class SapErps:
    def __init__(self, settings: SapSettings, transport: httpx.BaseTransport | None = None):
        self.settings, self.transport = settings, transport
        self.logins = {u.user.upper(): login for login, u in settings.users.items()}
        self.connections: dict[str, SapERP] = {}
        self.lock = threading.Lock()

    def as_user(self, login: str) -> SapERP:
        if login not in self.settings.users:
            raise ERPDenied(f"{login} has no SAP user.")
        with self.lock:
            if login not in self.connections:
                self.connections[login] = SapERP(self, login)
            return self.connections[login]


class SapERP:
    settle_seconds = 1200  # a work process gets 600 by default (rdisp/max_wprun_time), and is said to take up to twice that

    def __init__(self, shared: SapErps, login: str):
        self._s, self.login = shared.settings, login
        self._logins = shared.logins
        user = self._s.users[login]
        # One client per person. SAP answers with a session cookie that outranks the password,
        # so a shared client would carry out one person's request as another.
        self._client = httpx.Client(timeout=60, transport=shared.transport, auth=(user.user, user.password) if user.password else None, headers={
            "Accept": "application/json", "Accept-Language": "en", **self._s.headers})
        self._cache: dict[str, tuple[float, Any]] = {}
        self._tokens: dict[str, str] = {}
        self._lock = threading.Lock()

    # ---------- the protocol ----------

    def _send(self, method: str, service: str, path: str, **more) -> httpx.Response:
        try:
            return self._client.request(method, f"{self._s.url.rstrip('/')}/sap/opu/odata/sap/{service}/{path}", **more)
        except (httpx.ConnectError, httpx.ConnectTimeout) as exc:
            raise ERPUnreachable("SAP cannot be reached.") from exc
        except httpx.HTTPError as exc:
            raise ERPUnavailable("SAP did not answer.") from exc

    def _answer(self, r: httpx.Response) -> dict:
        if r.is_success:
            try:
                return r.json()["d"]
            except (ValueError, KeyError, TypeError) as exc:
                raise ERPUnavailable("SAP sent an answer that makes no sense.") from exc
        if r.status_code in (401, 403):
            raise ERPDenied(f"SAP does not allow {self.login} to do this.")
        try:
            message = r.json()["error"]["message"]["value"].strip()
        except (ValueError, KeyError, TypeError, AttributeError):
            message = ""
        if r.status_code in (429, 502, 503, 504) or (r.status_code >= 500 and not message):
            raise ERPUnavailable("SAP is not available.")
        raise ERPError(f"SAP refused: {message or f'HTTP {r.status_code}'}")

    def _all(self, service: str, entity: str, by: str, **options: str) -> list[dict]:
        """Every record, asked for in pages. One answer with thousands of partners is too much for SAP's gateway, and a page must never pass for the list."""
        fixed = {"$format": "json", "$inlinecount": "allpages", "$orderby": by, "$top": str(PAGE)} | {f"${k}": v for k, v in options.items()}
        rows: list[dict] = []
        while True:
            d = self._answer(self._send("GET", service, entity, params=fixed | ({"$skip": str(len(rows))} if rows else {})))
            try:
                page, total = d["results"], int(d["__count"])
            except (KeyError, TypeError, ValueError) as exc:
                raise ERPUnavailable("SAP did not say how long a list is.") from exc
            rows += page
            if len(rows) >= total:
                return rows
            if not page:
                raise ERPUnavailable("SAP sent only part of a list.")

    def _post(self, service: str, entity: str, body: dict) -> dict:
        """SAP takes a write only with a token it handed out before in the same session."""
        with self._lock:
            for attempt in (1, 2):
                if service not in self._tokens:
                    r = self._send("GET", service, "", headers={"X-CSRF-Token": "Fetch"})
                    if not r.is_success:
                        self._answer(r)
                    self._tokens[service] = r.headers.get("x-csrf-token", "")
                r = self._send("POST", service, entity, json=body, headers={"X-CSRF-Token": self._tokens[service]})
                expired = r.status_code == 403 and r.headers.get("x-csrf-token", "").lower() == "required"
                if not expired or attempt == 2:
                    return self._answer(r)
                del self._tokens[service]  # turned away at the door, so nothing was written and a second try is safe
        raise AssertionError("unreachable")

    def _cached(self, name: str, load) -> Any:
        """Customers and articles change slowly. Prices, stock, credit and orders are never cached."""
        hit = self._cache.get(name)
        if hit and time.monotonic() - hit[0] < MASTER_DATA_SECONDS:
            return hit[1]
        value = load()
        self._cache[name] = (time.monotonic(), value)
        return value

    def _sales_area(self, division: str = "Division") -> str:
        return (f"SalesOrganization eq {_text(self._s.sales_organization)} and DistributionChannel eq {_text(self._s.distribution_channel)} "
                f"and {division} eq {_text(self._s.division)}")

    # ---------- reading ----------

    def customers(self) -> list[Customer]:
        return self._cached("customers", self._customers)

    def _customers(self) -> list[Customer]:
        """In SAP a delivery address is a customer of its own, tied to the buyer as its ship-to party."""
        area = self._sales_area()
        deleted = {r["Customer"] for r in self._all(PARTNERS, "A_CustomerSalesArea", "Customer", filter=area) if r["DeletionIndicator"]}
        roles = self._all(PARTNERS, "A_CustSalesPartnerFunc", "Customer,PartnerFunction,PartnerCounter", filter=area)
        partners = self._all(PARTNERS, "A_BusinessPartner", "BusinessPartner", filter="Customer ne ''", expand="to_BusinessPartnerAddress/to_EmailAddress")
        persons = self._all(PARTNERS, "A_BusinessPartner", "BusinessPartner", filter="BusinessPartnerCategory eq '1'",
                            select="BusinessPartner,FirstName,LastName")
        contacts = self._all(PARTNERS, "A_BusinessPartnerContact", "RelationshipNumber", expand="to_ContactAddress/to_EmailAddress")
        vat = {r["Customer"]: r["VATRegistration"] for r in self._all(PARTNERS, "A_Customer", "Customer")}
        by_number = {p["BusinessPartner"]: p for p in persons}
        by_customer = {p["Customer"]: p for p in partners if p["Customer"]}
        clerks = {u.personnel: login for login, u in self._s.users.items() if u.personnel}
        out = []
        for number in sorted({r["Customer"] for r in roles if r["PartnerFunction"] == "SP"} - deleted):
            partner = by_customer.get(number)
            if partner is None:
                continue  # this person may not see the customer
            mine = [r for r in roles if r["Customer"] == number]
            people = [c for c in contacts if c["BusinessPartnerCompany"] == partner["BusinessPartner"]]
            names = [by_number[c["BusinessPartnerPerson"]] for c in people if c["BusinessPartnerPerson"] in by_number]
            places = [by_customer[r["BPCustomerNumber"]] for r in mine
                      if r["PartnerFunction"] == "SH" and r["BPCustomerNumber"] in by_customer]
            mail = [e["EmailAddress"] for a in [*_many(partner, "to_BusinessPartnerAddress"),
                                                *(a for c in people for a in _many(c, "to_ContactAddress"))] for e in _many(a, "to_EmailAddress")]
            out.append(Customer(
                number=number, name=partner["BusinessPartnerFullName"], vat=vat.get(number) or None,
                domains=sorted({m.rsplit("@", 1)[1].lower() for m in mail if "@" in m}),
                clerk=next((clerks[r["PersonnelNumber"]] for r in mine if r["PartnerFunction"] == self._s.sales_employee_function
                            and r["PersonnelNumber"] in clerks), None),
                contacts=[f"{p['FirstName']} {p['LastName']}".strip() for p in names],
                addresses=[a for a in map(_address, places) if a]))
        return out

    def articles(self) -> list[Article]:
        return [a for a, _ in self._articles().values()]

    def _articles(self) -> dict[str, tuple[Article, dict[str, Decimal]]]:
        """Articles by number, each with the pieces per unit of measure."""
        def load():
            area = (f"ProductSalesOrg eq {_text(self._s.sales_organization)} "
                    f"and ProductDistributionChnl eq {_text(self._s.distribution_channel)}")
            sold = {r["Product"]: r for r in self._all(PRODUCTS, "A_ProductSalesDelivery", "Product", filter=area)}
            out = {}
            for p in self._all(PRODUCTS, "A_Product", "Product", expand="to_Description,to_ProductUnitsOfMeasure"):
                sales = sold.get(p["Product"])
                if sales is None or p["BaseUnit"] != self._s.piece_unit:
                    continue  # not sold here, or counted in kilograms or metres, which the desk does not handle
                units = {u["AlternativeUnit"]: Decimal(u["QuantityNumerator"]) / Decimal(u["QuantityDenominator"])
                         for u in _many(p, "to_ProductUnitsOfMeasure") if Decimal(u["QuantityDenominator"])}
                units[self._s.piece_unit] = Decimal(1)
                texts = {t["Language"]: t["ProductDescription"] for t in _many(p, "to_Description")}
                out[p["Product"]] = (Article(
                    sku=p["Product"], description=texts.get(self._s.language) or next(iter(texts.values()), p["Product"]),
                    ean=p["ProductStandardID"] or None, pack=int(units.get(self._s.pack_unit, 1)), carton=int(units.get(self._s.carton_unit, 1)),
                    active=not (p["IsMarkedForDeletion"] or p["CrossPlantStatus"] or sales["IsMarkedForDeletion"]
                                or sales["ProductSalesStatus"])), units)
            return out
        return self._cached("articles", load)

    def price(self, customer_number: str, sku: str, quantity: Decimal) -> Decimal:
        """What SAP itself would charge, with every scale and discount. A simulated order is never saved."""
        return self._simulate(SalesOrder(customer_number=customer_number, lines=[OrderLine(sku=sku, quantity=quantity, unit_price=Decimal(0))]))[0]

    def _simulate(self, order: SalesOrder) -> list[Decimal]:
        body = self._body(order)
        for x in body["to_Item"]:
            x["to_PricingElement"] = []  # SAP fills in only what is asked for
        items = _many(self._post(SIMULATION, "A_SalesOrderSimulation", body), "to_Item")
        items = sorted(items, key=lambda x: int(x["SalesOrderItem"]))
        if [x["Material"] for x in items] != [x.sku for x in order.lines]:
            raise ERPError("SAP would replace or add articles on this order. Enter it in SAP.")
        if any(x["TransactionCurrency"] != self._s.currency for x in items):
            raise ERPError(f"SAP bills this customer in {items[0]['TransactionCurrency']}, and the desk works in {self._s.currency}.")
        if not all(_many(x, "to_PricingElement") for x in items):
            raise ERPError("SAP has no price for an article on this order.")
        return [self._per_piece(x) for x in items]

    def _per_piece(self, item: dict) -> Decimal:
        """The price of one piece. SAP rounds the value of a line to cents, so the condition is used where it explains that value exactly."""
        units = self._articles()[item["Material"]][1] if item["Material"] in self._articles() else {}
        pieces = Decimal(item["RequestedQuantity"]) * units.get(item["RequestedQuantityUnit"], Decimal(1))
        net = Decimal(item["NetAmount"])
        if not pieces:
            return Decimal(0)
        for c in _many(item, "to_PricingElement"):
            if (c["ConditionClass"] == "B" and c["ConditionCalculationType"] == "C" and not c["ConditionInactiveReason"]
                    and not c["ConditionIsForStatistics"] and Decimal(c["ConditionQuantity"] or 0) and c["ConditionQuantityUnit"] in units):
                each = Decimal(c["ConditionRateValue"]) / (Decimal(c["ConditionQuantity"]) * units[c["ConditionQuantityUnit"]])
                if abs(each * pieces - net) <= Decimal("0.005"):
                    return _exact(each)
        return _exact(net / pieces)

    def stock(self, sku: str) -> Decimal:
        """Free to use in the warehouse. What other open orders have reserved is not taken off."""
        where = f"Material eq {_text(sku)} and InventoryStockType eq '01' and InventorySpecialStockType eq ''"
        if self._s.plant:
            where += f" and Plant eq {_text(self._s.plant)}"
        rows = self._all(STOCK, "A_MatlStkInAcctMod", "Plant,StorageLocation,Batch", filter=where)
        return sum((Decimal(r["MatlWrhsStkQtyInMatlBaseUnit"]) for r in rows), Decimal(0))

    def credit(self, customer_number: str, lines: list[OrderLine]) -> Credit:
        """SAP checks these lines itself, with the unpaid invoices that no interface shows."""
        if not lines:
            return Credit(None, Decimal(0))
        body = self._body(SalesOrder(customer_number=customer_number, lines=lines)) | {"to_Credit": {}}
        verdict = self._post(SIMULATION, "A_SalesOrderSimulation", body).get("to_Credit") or {}
        status = verdict.get("TotalCreditCheckStatus")
        if status is None:
            raise ERPUnavailable("SAP left out the credit check.")
        return Credit(None, Decimal(0), passed=status not in ("B", "C") if status else None)  # empty: SAP checks no credit here

    def orders(self, customer_number: str, days: int = 365) -> list[StoredOrder]:
        since = date.today() - timedelta(days=days)
        return self._orders(f"SoldToParty eq {_text(customer_number)} and CreationDate ge datetime'{since.isoformat()}T00:00:00'")

    def find_by_origin(self, origin: str) -> StoredOrder | None:
        found = self._orders(f"{MARK} eq {_text(origin)}")
        return found[0] if found else None

    def _orders(self, where: str) -> list[StoredOrder]:
        out = []
        for r in self._all(ORDERS, "A_SalesOrder", "SalesOrder", filter=where, expand="to_Partner,to_Item/to_PricingElement"):
            if r["OverallSDDocumentRejectionSts"] == "C":
                continue  # rejected in full, which is how SAP cancels an order
            lines = []
            for x in _many(r, "to_Item"):
                if x["SalesDocumentRjcnReason"]:
                    continue
                units = self._articles().get(x["Material"], (None, {}))[1]
                unit = x["RequestedQuantityUnit"]
                known = unit in units or unit == self._s.piece_unit
                lines.append(OrderLine(
                    sku=x["Material"] if known else f"{x['Material']} in {unit}",  # stays visible and matches nothing
                    quantity=_exact(Decimal(x["RequestedQuantity"]) * units.get(unit, Decimal(1))), unit_price=self._per_piece(x)))
            out.append(StoredOrder(
                reference=r["SalesOrder"], customer_number=r["SoldToParty"], po_number=r["PurchaseOrderByCustomer"] or None,
                origin=r[MARK] or None,
                created_by=self._logins.get(r["CreatedByUser"], r["CreatedByUser"]) or None, created_on=_day(r["CreationDate"]),
                delivery_date=_day(r["RequestedDeliveryDate"]), lines=lines,
                address_code=next((p["Customer"] for p in _many(r, "to_Partner") if p["PartnerFunction"] == "SH"), None)))
        return out

    # ---------- writing ----------

    def create_order(self, order: SalesOrder, origin: str) -> str:
        customer = next((c for c in self.customers() if c.number == order.customer_number), None)
        if customer is None:
            raise ERPError(f"Customer {order.customer_number} does not exist in SAP.")
        if order.address_code not in {a.code for a in customer.addresses}:
            raise ERPError("The delivery address does not exist in SAP.")
        if len(order.po_number or "") > 35:
            raise ERPError("SAP keeps at most 35 characters of an order number.")
        if len(origin) > 35:
            raise ERPError("The origin mark is too long for SAP.")
        for line, price in zip(order.lines, self._simulate(order)):
            if price != line.unit_price:
                raise ERPError(f"SAP charges {price:f} for {line.sku}, not {line.unit_price:f}. Nothing was entered. Change the price in SAP first.")
        saved = self._post(ORDERS, "A_SalesOrder", self._body(order) | {MARK: origin})
        return saved["SalesOrder"]

    def _body(self, order: SalesOrder) -> dict:
        body: dict[str, Any] = {
            "SalesOrderType": self._s.order_type, "SalesOrganization": self._s.sales_organization,
            "DistributionChannel": self._s.distribution_channel, "OrganizationDivision": self._s.division,
            "SoldToParty": order.customer_number,
            "to_Item": [{"SalesOrderItem": str(10 * i), "Material": x.sku, "RequestedQuantity": f"{x.quantity:f}",
                         "RequestedQuantityUnit": self._s.piece_unit} for i, x in enumerate(order.lines, 1)]}
        if order.po_number:
            body["PurchaseOrderByCustomer"] = order.po_number
        if order.delivery_date:
            midnight = datetime(order.delivery_date.year, order.delivery_date.month, order.delivery_date.day, tzinfo=UTC)
            body["RequestedDeliveryDate"] = f"/Date({int(midnight.timestamp()) * 1000})/"
        if order.address_code:
            body["to_Partner"] = [{"PartnerFunction": "SH", "Customer": order.address_code}]
        return body


def _text(value: str) -> str:
    """A value inside a filter. Doubling the quote keeps text from becoming part of the query."""
    return "'" + value.replace("'", "''") + "'"


def _many(row: dict, name: str) -> list[dict]:
    """An expanded list. One that was not expanded is only a link, and that must not read as an empty list."""
    value = row.get(name)
    if isinstance(value, dict) and "results" in value:
        return value["results"]
    if isinstance(value, list):
        return value
    raise ERPUnavailable(f"SAP left out {name}.")


def _day(value: str | None) -> date | None:
    found = re.fullmatch(r"/Date\((-?\d+)(?:[+-]\d+)?\)/", value or "")
    return (datetime(1970, 1, 1) + timedelta(milliseconds=int(found[1]))).date() if found else None


def _address(partner: dict) -> Address | None:
    places = _many(partner, "to_BusinessPartnerAddress")
    if not places:
        return None
    a = places[0]
    parts = [a["StreetName"], a["HouseNumber"]]
    if a["Country"] in NUMBER_FIRST:
        parts.reverse()
    return Address(code=partner["Customer"], name=partner["BusinessPartnerFullName"], street=" ".join(p for p in parts if p),
                   postcode=a["PostalCode"], city=a["CityName"], country=a["Country"])


def _exact(number: Decimal) -> Decimal:
    return number.quantize(Decimal("0.000001")).normalize()
