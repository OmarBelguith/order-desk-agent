"""A stand-in for SAP S/4HANA, filled with the made-up distributor.

This is not SAP. It speaks the OData V2 dialect of the released services as far
as the connector uses them, and it is strict: a field, filter or link that is
not listed below is refused. `scripts/sap_sandbox.py` compares that list with the
live definitions of SAP's public sandbox, so a wrong field cannot hide here.

    python -m orderdesk.demo.sap     # serves it on port 8900 and writes sap.json for the desk
"""

from __future__ import annotations

import base64
import json
import re
import secrets
import socket
import threading
import time
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, date, datetime, timedelta
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation
from pathlib import Path

import uvicorn
from fastapi import FastAPI, Request, Response
from fastapi.responses import JSONResponse

from . import catalog

CENT = Decimal("0.01")
PIECE = "PC"
AREA = ("1010", "10", "00")
SAP_USERS = {"jonas@kranich.example": "JREUTER", "mara@kranich.example": "MLINDQVIST", "petra@kranich.example": "PHOLM",
             "audit@kranich.example": "YORTH", "orderdesk-reader@kranich.example": "ORDERDESK"}
PERSONNEL = {"jonas@kranich.example": "1001", "mara@kranich.example": "1002"}
ROLES = {SAP_USERS[u["login"]]: u["role"] for u in [*catalog.CLERKS, catalog.READER]}

# service -> entity set -> (key fields, other fields, links to other sets).
# A type follows the colon: D decimal, T date, B boolean, and nothing for text.
_ITEM = ("Material RequestedQuantity:D RequestedQuantityUnit NetAmount:D TransactionCurrency SalesDocumentRjcnReason")
_CONDITION = ("ConditionType ConditionClass ConditionCalculationType ConditionRateValue:D ConditionCurrency ConditionQuantity:D "
              "ConditionQuantityUnit ConditionAmount:D ConditionInactiveReason ConditionIsForStatistics:B")
_HEADER = ("SalesOrderType SalesOrganization DistributionChannel OrganizationDivision SoldToParty PurchaseOrderByCustomer "
           "RequestedDeliveryDate:T TransactionCurrency")
SERVICES = {
    "API_SALES_ORDER_SRV": {
        "A_SalesOrder": ("SalesOrder", _HEADER + " PurchaseOrderByShipToParty CreatedByUser CreationDate:T TotalNetAmount:D "
                         "OverallSDProcessStatus OverallSDDocumentRejectionSts TotalCreditCheckStatus",
                         {"to_Item": "A_SalesOrderItem", "to_Partner": "A_SalesOrderHeaderPartner"}),
        "A_SalesOrderItem": ("SalesOrder SalesOrderItem", _ITEM, {"to_PricingElement": "A_SalesOrderItemPrElement"}),
        "A_SalesOrderItemPrElement": ("SalesOrder SalesOrderItem PricingProcedureStep PricingProcedureCounter", _CONDITION, {}),
        "A_SalesOrderHeaderPartner": ("SalesOrder PartnerFunction", "Customer", {}),
    },
    "API_SALES_ORDER_SIMULATION_SRV": {
        "A_SalesOrderSimulation": ("SalesOrder", _HEADER, {"to_Item": "A_SalesOrderItemSimulation", "to_Partner": "A_SalesOrderPartnerSimulation",
                                                          "to_Credit": "A_SalesOrderCreditSimulation"}),
        "A_SalesOrderItemSimulation": ("SalesOrder SalesOrderItem", _ITEM, {"to_PricingElement": "A_SalesOrderItmPrcgElmntSimln"}),
        "A_SalesOrderItmPrcgElmntSimln": ("SalesOrder SalesOrderItem PricingProcedureStep PricingProcedureCounter", _CONDITION, {}),
        "A_SalesOrderPartnerSimulation": ("SalesOrder PartnerFunction", "Customer", {}),
        "A_SalesOrderCreditSimulation": ("SalesOrder", "TotalCreditCheckStatus", {}),
    },
    "API_BUSINESS_PARTNER": {
        "A_BusinessPartner": ("BusinessPartner", "Customer BusinessPartnerCategory BusinessPartnerFullName FirstName LastName",
                              {"to_BusinessPartnerAddress": "A_BusinessPartnerAddress"}),
        "A_BusinessPartnerAddress": ("BusinessPartner AddressID", "StreetName HouseNumber PostalCode CityName Country",
                                     {"to_EmailAddress": "A_AddressEmailAddress"}),
        "A_AddressEmailAddress": ("AddressID Person OrdinalNumber", "EmailAddress", {}),
        "A_BusinessPartnerContact": ("RelationshipNumber BusinessPartnerCompany BusinessPartnerPerson ValidityEndDate:T", "",
                                     {"to_ContactAddress": "A_BPContactToAddress"}),
        "A_BPContactToAddress": ("RelationshipNumber BusinessPartnerCompany BusinessPartnerPerson ValidityEndDate:T AddressID", "",
                                 {"to_EmailAddress": "A_AddressEmailAddress"}),
        "A_Customer": ("Customer", "VATRegistration", {}),
        "A_CustomerSalesArea": ("Customer SalesOrganization DistributionChannel Division", "DeletionIndicator:B", {}),
        "A_CustSalesPartnerFunc": ("Customer SalesOrganization DistributionChannel Division PartnerCounter PartnerFunction",
                                   "BPCustomerNumber PersonnelNumber", {}),
    },
    "API_PRODUCT_SRV": {
        "A_Product": ("Product", "BaseUnit ProductStandardID CrossPlantStatus IsMarkedForDeletion:B",
                      {"to_Description": "A_ProductDescription", "to_ProductUnitsOfMeasure": "A_ProductUnitsOfMeasure"}),
        "A_ProductDescription": ("Product Language", "ProductDescription", {}),
        "A_ProductUnitsOfMeasure": ("Product AlternativeUnit", "QuantityNumerator:D QuantityDenominator:D", {}),
        "A_ProductSalesDelivery": ("Product ProductSalesOrg ProductDistributionChnl", "ProductSalesStatus IsMarkedForDeletion:B", {}),
    },
    "API_MATERIAL_STOCK_SRV": {
        "A_MatlStkInAcctMod": ("Material Plant StorageLocation Batch Supplier Customer WBSElementInternalID SDDocument SDDocumentItem "
                               "InventorySpecialStockType InventoryStockType", "MatlWrhsStkQtyInMatlBaseUnit:D", {}),
    },
}
# Fields SAP fills in itself and refuses in a new order.
READ_ONLY = {
    "A_SalesOrder": {"CreatedByUser", "CreationDate", "TotalNetAmount", "OverallSDProcessStatus", "OverallSDDocumentRejectionSts",
                     "TotalCreditCheckStatus"},
    "A_SalesOrderItem": {"SalesOrder", "NetAmount", "TransactionCurrency"},
    "A_SalesOrderHeaderPartner": {"SalesOrder"},
    "A_SalesOrderItemSimulation": {"SalesOrder", "NetAmount", "TransactionCurrency"},
    "A_SalesOrderPartnerSimulation": {"SalesOrder"},
}
TYPES = {"": "Edm.String", "D": "Edm.Decimal", "T": "Edm.DateTime", "B": "Edm.Boolean"}


def fields(service: str, entity: str) -> dict[str, str]:
    keys, others, _ = SERVICES[service][entity]
    return {name: TYPES[kind] for name, _, kind in (f.partition(":") for f in f"{keys} {others}".split())}


class Refused(Exception):
    def __init__(self, status: int, message: str, headers: dict | None = None):
        self.status, self.message, self.headers = status, message, headers


class SapStandIn:
    def __init__(self, today: date | None = None, page: int = 25):
        self.today, self.page = today or date.today(), page
        self.sessions: dict[str, str] = {}
        self.tokens: dict[str, str] = {}
        self.discounts: dict[tuple[str, str], Decimal] = {}  # percent, by customer and article
        self.unpriced: set[str] = set()
        self.lock = threading.RLock()
        self.rows: dict[str, list[dict]] = {entity: [] for sets in SERVICES.values() for entity in sets}
        self.customers = {c["number"]: c for c in catalog.CUSTOMERS}
        self._fill()

    # ---------- data ----------

    def add(self, service: str, entity: str, **values) -> None:
        empty = {"Edm.String": "", "Edm.Decimal": "0", "Edm.DateTime": None, "Edm.Boolean": False}
        known = fields(service, entity)
        assert not set(values) - set(known), (entity, set(values) - set(known))
        self.rows[entity].append({name: empty[kind] for name, kind in known.items()} | values)

    def _fill(self) -> None:
        area = dict(zip(("SalesOrganization", "DistributionChannel", "Division"), AREA))
        bp, product = "API_BUSINESS_PARTNER", "API_PRODUCT_SRV"
        forever, serial = _odata_date(date(9999, 12, 31)), 0

        def partner(number: str, name: str, a: dict, mail: str = "") -> None:
            first = a["country"] in ("FR", "GB")
            found = re.fullmatch(r"(\d+) (.+)" if first else r"(.+) (\d+)", a["street"])
            street, house = (found[2], found[1]) if found and first else (found[1], found[2]) if found else (a["street"], "")
            self.add(bp, "A_BusinessPartner", BusinessPartner=number, Customer=number, BusinessPartnerCategory="2", BusinessPartnerFullName=name)
            self.add(bp, "A_BusinessPartnerAddress", BusinessPartner=number, AddressID=f"A{number}", StreetName=street, HouseNumber=house,
                     PostalCode=a["postcode"], CityName=a["city"], Country=a["country"])
            if mail:
                self.add(bp, "A_AddressEmailAddress", AddressID=f"A{number}", OrdinalNumber="1", EmailAddress=mail)
            self.add(bp, "A_CustomerSalesArea", Customer=number, **area)

        for c in catalog.CUSTOMERS:
            number = c["number"]
            partner(number, c["name"], c["addresses"][0], f"info@{c['domains'][0]}")
            self.add(bp, "A_Customer", Customer=number, VATRegistration=c["vat"])
            roles = [("SP", number, ""), *(("SH", a["code"], "") for a in c["addresses"]), ("VE", "", PERSONNEL[c["clerk"]])]
            for i, (role, other, personnel) in enumerate(roles):
                self.add(bp, "A_CustSalesPartnerFunc", Customer=number, **area, PartnerCounter=str(i), PartnerFunction=role,
                         BPCustomerNumber=other, PersonnelNumber=personnel)
            for a in c["addresses"]:
                partner(a["code"], a["name"], a)
                self.add(bp, "A_Customer", Customer=a["code"])
            for name in c["contacts"]:
                serial += 1
                first, last = name.split(" ", 1)
                who = f"9{serial:04d}"
                self.add(bp, "A_BusinessPartner", BusinessPartner=who, BusinessPartnerCategory="1", BusinessPartnerFullName=name,
                         FirstName=first, LastName=last)
                link = {"RelationshipNumber": str(serial), "BusinessPartnerCompany": number, "BusinessPartnerPerson": who, "ValidityEndDate": forever}
                self.add(bp, "A_BusinessPartnerContact", **link)
                self.add(bp, "A_BPContactToAddress", **link, AddressID=f"C{serial}")
                self.add(bp, "A_AddressEmailAddress", AddressID=f"C{serial}", OrdinalNumber="1",
                         EmailAddress=f"{last.split()[-1].lower()}@{c['domains'][0]}")
        for a in catalog.ARTICLES:
            sku = a["sku"]
            self.add(product, "A_Product", Product=sku, BaseUnit=PIECE, ProductStandardID=a["ean"])
            self.add(product, "A_ProductDescription", Product=sku, Language="DE", ProductDescription=a["description"])
            for unit, size in ((PIECE, 1), ("PAC", a["pack"]), ("CAR", a["carton"])):
                self.add(product, "A_ProductUnitsOfMeasure", Product=sku, AlternativeUnit=unit, QuantityNumerator=str(size), QuantityDenominator="1")
            self.add(product, "A_ProductSalesDelivery", Product=sku, ProductSalesOrg=AREA[0], ProductDistributionChnl=AREA[1],
                     ProductSalesStatus="" if a["active"] else "Z1")
            for kind, amount in (("01", a["stock"]), ("07", 77)):  # 07 is blocked stock, which nobody may sell
                self.add("API_MATERIAL_STOCK_SRV", "A_MatlStkInAcctMod", Material=sku, Plant="1010", StorageLocation="101A",
                         InventoryStockType=kind, MatlWrhsStkQtyInMatlBaseUnit=str(amount))
        for c in catalog.CUSTOMERS:
            self.save("ORDERDESK", {"SoldToParty": c["number"], "PurchaseOrderByCustomer": f"ALT-{c['number']}", "to_Item": [
                {"Material": s, "RequestedQuantity": str(q), "RequestedQuantityUnit": PIECE} for s, q in c["usual"].items()]},
                self.today - timedelta(days=60), status="C")

    # ---------- what SAP does with an order ----------

    def _priced(self, body: dict) -> tuple[dict, list[dict], list[dict], list[dict]]:
        customer = self.customers.get(body.get("SoldToParty", ""))
        if customer is None:
            raise Refused(400, f"Sold-to party {body.get('SoldToParty')} not maintained for sales area {' '.join(AREA)}")
        units = {(r["Product"], r["AlternativeUnit"]): Decimal(r["QuantityNumerator"]) for r in self.rows["A_ProductUnitsOfMeasure"]}
        listed = {a["sku"]: a for a in catalog.ARTICLES}
        items, conditions = [], []
        for i, x in enumerate(body.get("to_Item", []), 1):
            sku, unit = x.get("Material", ""), x.get("RequestedQuantityUnit", PIECE)
            if sku not in listed or not listed[sku]["active"]:
                raise Refused(400, f"Material {sku} is not defined for sales org.{AREA[0]}, distr.chan.{AREA[1]}, language EN")
            if (sku, unit) not in units:
                raise Refused(400, f"Unit {unit} is not defined for material {sku}")
            if sku in self.unpriced:
                raise Refused(400, f"Mandatory condition PPR0 is missing for material {sku}")
            pieces = Decimal(x["RequestedQuantity"]) * units[sku, unit]
            price = customer["agreed"].get(sku, listed[sku]["list_price"])
            value = (price * pieces).quantize(CENT, ROUND_HALF_UP)
            off = (value * self.discounts.get((customer["number"], sku), Decimal(0)) / 100).quantize(CENT, ROUND_HALF_UP)
            key = {"SalesOrderItem": x.get("SalesOrderItem") or str(10 * i)}
            shared = {"ConditionCurrency": "EUR", "PricingProcedureCounter": "1"}
            conditions.append(key | shared | {
                "PricingProcedureStep": "10", "ConditionType": "PPR0", "ConditionClass": "B", "ConditionCalculationType": "C",
                "ConditionRateValue": str(price * 100), "ConditionQuantity": "100", "ConditionQuantityUnit": PIECE, "ConditionAmount": str(value)})
            if off:
                conditions.append(key | shared | {"PricingProcedureStep": "100", "ConditionType": "DMAT", "ConditionClass": "A",
                                                  "ConditionCalculationType": "A", "ConditionAmount": str(-off)})
            items.append(key | {"Material": sku, "RequestedQuantity": x["RequestedQuantity"], "RequestedQuantityUnit": unit,
                                "NetAmount": str(value - off), "TransactionCurrency": "EUR"})
        partners = {p["PartnerFunction"]: p["Customer"] for p in body.get("to_Partner", [])}
        places = [a["code"] for a in customer["addresses"]]
        if partners.get("SH", places[0]) not in places:
            raise Refused(400, f"Ship-to party {partners['SH']} is not assigned to sold-to party {customer['number']}")
        partners = {"SP": customer["number"], "SH": places[0]} | partners
        header = {k: v for k, v in body.items() if not k.startswith("to_")} | {"TransactionCurrency": "EUR"}
        return header, items, conditions, [{"PartnerFunction": k, "Customer": v} for k, v in partners.items()]

    def _credit_status(self, customer: str, items: list[dict]) -> str:
        """A passed, B did not. Unpaid invoices count, although no service shows them."""
        since = self.today - timedelta(days=30)
        numbers = {o["SalesOrder"] for o in self.rows["A_SalesOrder"] if o["SoldToParty"] == customer and _day(o["CreationDate"]) >= since}
        owed = self.customers[customer]["open_balance"] + sum(
            Decimal(x["NetAmount"]) for x in [*items, *(r for r in self.rows["A_SalesOrderItem"] if r["SalesOrder"] in numbers)])
        return "B" if owed > self.customers[customer]["credit_limit"] else "A"

    def save(self, user: str, body: dict, day: date | None = None, status: str = "A") -> str:
        service = "API_SALES_ORDER_SRV"
        header, items, conditions, partners = self._priced(body)
        number = str(len(self.rows["A_SalesOrder"]) + 1)
        self.add(service, "A_SalesOrder", **header | {
            "SalesOrder": number, "CreatedByUser": user, "CreationDate": _odata_date(day or self.today), "OverallSDProcessStatus": status,
            "OverallSDDocumentRejectionSts": "A", "TotalCreditCheckStatus": self._credit_status(header["SoldToParty"], items),
            "TotalNetAmount": str(sum(Decimal(x["NetAmount"]) for x in items))})
        for entity, rows in (("A_SalesOrderItem", items), ("A_SalesOrderItemPrElement", conditions), ("A_SalesOrderHeaderPartner", partners)):
            for r in rows:
                self.add(service, entity, SalesOrder=number, **r)
        return number

    # ---------- the protocol ----------

    def handle(self, method: str, service: str, entity: str, query: dict[str, str], headers, cookies, body) -> Response:
        user, session = self._sign_in(headers, cookies)
        if service not in SERVICES or (entity and entity not in SERVICES[service]):
            raise Refused(404, f"No service or entity set {service}/{entity}")
        out = {}
        if headers.get("x-csrf-token", "").lower() == "fetch":
            out["x-csrf-token"] = self.tokens.setdefault(session, secrets.token_urlsafe(12))
        if not entity:
            answer = JSONResponse({"d": {"EntitySets": list(SERVICES[service])}}, headers=out)
        elif method == "GET":
            answer = JSONResponse({"d": self._list(service, entity, query, headers)}, headers=out)
        else:
            if headers.get("x-csrf-token") != self.tokens.get(session, object()):
                raise Refused(403, "CSRF token validation failed", {"x-csrf-token": "Required"})
            answer = JSONResponse({"d": self._write(user, service, entity, body)}, 201)
        answer.set_cookie("SAP_SESSIONID", session, httponly=True)
        return answer

    def _sign_in(self, headers, cookies) -> tuple[str, str]:
        if cookies.get("SAP_SESSIONID") in self.sessions:  # the session wins over the password, as in SAP
            return self.sessions[cookies["SAP_SESSIONID"]], cookies["SAP_SESSIONID"]
        try:
            user, _, password = base64.b64decode(headers.get("authorization", "").removeprefix("Basic ")).decode().partition(":")
        except ValueError:
            user = password = ""
        if user.upper() not in ROLES or not secrets.compare_digest(password, f"demo-{user.lower()}"):
            raise Refused(401, "Logon failed")
        session = secrets.token_urlsafe(12)
        self.sessions[session] = user.upper()
        return user.upper(), session

    def _write(self, user: str, service: str, entity: str, body: dict) -> dict:
        if entity not in ("A_SalesOrder", "A_SalesOrderSimulation"):
            raise Refused(405, "Method not allowed")
        self._valid(service, entity, body)
        if entity == "A_SalesOrderSimulation":
            header, items, conditions, partners = self._priced(body)
            for x in items:
                x["to_PricingElement"] = [c for c in conditions if c["SalesOrderItem"] == x["SalesOrderItem"]]
            asked = [set(x) for x in body["to_Item"]]
            items = [x if "to_PricingElement" in a else {k: v for k, v in x.items() if k != "to_PricingElement"} for x, a in zip(items, asked)]
            credit = {"to_Credit": {"SalesOrder": "", "TotalCreditCheckStatus": self._credit_status(header["SoldToParty"], items)}}
            return header | (credit if "to_Credit" in body else {}) | {"SalesOrder": "", "to_Item": {"results": [
                x | {"to_PricingElement": {"results": x["to_PricingElement"]}} if "to_PricingElement" in x else x for x in self._whole(service, items)]}}
        role, customer = ROLES[user], self.customers.get(body.get("SoldToParty", ""))
        if role not in ("clerk", "manager") or (role == "clerk" and customer and SAP_USERS[customer["clerk"]] != user):
            raise Refused(403, "No authorization to create sales orders for this customer")
        with self.lock:
            number = self.save(user, body)
        return next(r for r in self.rows["A_SalesOrder"] if r["SalesOrder"] == number)

    def _whole(self, service: str, items: list[dict]) -> list[dict]:
        blank = {name: "0" if kind == "Edm.Decimal" else False if kind == "Edm.Boolean" else ""
                 for name, kind in fields(service, "A_SalesOrderItmPrcgElmntSimln").items()}
        return [x | {"to_PricingElement": [blank | c for c in x["to_PricingElement"]]} if "to_PricingElement" in x else x for x in items]

    def _valid(self, service: str, entity: str, body: dict) -> None:
        known, links = fields(service, entity), SERVICES[service][entity][2]
        for name, value in body.items():
            if name in links:
                for child in value if isinstance(value, list) else []:
                    self._valid(service, links[name], child)
                continue
            if name not in known:
                raise Refused(400, f"Property {name} is invalid")
            if name in READ_ONLY.get(entity, ()):
                raise Refused(400, f"Property {name} cannot be set")
            good = _fits(value, known[name])
            if not good or (name in ("PurchaseOrderByCustomer", "PurchaseOrderByShipToParty") and len(value) > 35):
                raise Refused(400, f"Property {name} has an invalid value")

    def _list(self, service: str, entity: str, query: dict[str, str], headers) -> dict:
        known = fields(service, entity)
        extra = set(query) - {"$format", "$inlinecount", "$orderby", "$filter", "$expand", "$select", "$top", "$skip"}
        if extra:
            raise Refused(400, f"Query option {sorted(extra)[0]} is not supported")
        rows = [r for r in self.rows[entity] if _matches(r, known, query.get("$filter", ""))]
        order = [f for f in query.get("$orderby", "").split(",") if f]
        for f in order:
            if f not in known:
                raise Refused(400, f"Property {f} not found")
        rows.sort(key=lambda r: [r[f].zfill(12) if r[f].isdigit() else r[f] for f in order])
        start = int(query.get("$skip", 0))
        page = rows[start:start + min(self.page, int(query.get("$top", self.page)))]
        paths = [p.strip().split("/") for p in query.get("$expand", "").split(",") if p.strip()]
        german = not headers.get("accept-language", "").lower().startswith("en")
        found = [self._expanded(service, entity, r, paths, german) for r in page]
        chosen = [f for f in query.get("$select", "").split(",") if f]
        if set(chosen) - set(known):
            raise Refused(400, f"Property {chosen} not found")
        out: dict = {"results": [{k: r[k] for k in chosen} for r in found] if chosen else found}
        if query.get("$inlinecount") == "allpages":
            out["__count"] = str(len(rows))
        return out

    def _expanded(self, service: str, entity: str, row: dict, paths: list[list[str]], german: bool) -> dict:
        out = dict(row)
        if german and "PartnerFunction" in out:  # the codes follow the language of the session
            out["PartnerFunction"] = {"SP": "AG", "SH": "WE"}.get(out["PartnerFunction"], out["PartnerFunction"])
        links = SERVICES[service][entity][2]
        for p in paths:
            if p[0] not in links:
                raise Refused(400, f"Navigation property {p[0]} not found")
        for name, target in links.items():
            deeper = [p[1:] for p in paths if p[0] == name]
            if not deeper:
                out[name] = {"__deferred": {"uri": f"{entity}/{name}"}}
                continue
            shared = [k for k in fields(service, target) if k in {f.partition(":")[0] for f in SERVICES[service][entity][0].split()}]
            if target == "A_AddressEmailAddress":
                shared = ["AddressID"]
            found = [r for r in self.rows[target] if all(r[k] == row[k] for k in shared)]
            out[name] = {"results": [self._expanded(service, target, r, [d for d in deeper if d], german) for r in found]}
        return out


def _fits(value: object, kind: str) -> bool:
    """OData V2 sends decimals and dates as text. A bare number is refused."""
    if kind == "Edm.Boolean":
        return isinstance(value, bool)
    if not isinstance(value, str):
        return False
    if kind == "Edm.DateTime":
        return bool(re.fullmatch(r"/Date\(-?\d+\)/", value))
    if kind == "Edm.Decimal":
        try:
            Decimal(value)
        except InvalidOperation:
            return False
    return True


def _odata_date(day: date) -> str:
    return f"/Date({int(datetime(day.year, day.month, day.day, tzinfo=UTC).timestamp()) * 1000})/"


def _day(value: str) -> date:
    return (datetime(1970, 1, 1) + timedelta(milliseconds=int(re.sub(r"[^\d-]", "", value)))).date()


def _matches(row: dict, known: dict[str, str], where: str) -> bool:
    """Comparisons joined with "and", which is all the connector asks for."""
    if not where:
        return True
    rest = where
    while rest:
        found = re.match(r"(\w+) (eq|ne|ge|le) ('(?:[^']|'')*'|datetime'[^']*'|true|false)(?: and |$)", rest)
        if not found or found[1] not in known:
            raise Refused(400, f"Invalid filter near {rest[:40]}")
        rest = rest[found.end():]
        value, text = row[found[1]], found[3]
        if text.startswith("datetime"):
            wanted: object = int(datetime.fromisoformat(text[9:-1]).replace(tzinfo=UTC).timestamp()) * 1000
            value = int(re.sub(r"\D", "", value)) if value else 0
        elif text in ("true", "false"):
            wanted = text == "true"
        else:
            wanted = text[1:-1].replace("''", "'")
        if not {"eq": value == wanted, "ne": value != wanted, "ge": value >= wanted, "le": value <= wanted}[found[2]]:
            return False
    return True


def create_app(sap: SapStandIn | None = None) -> FastAPI:
    app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)
    app.state.sap = sap or SapStandIn()

    @app.exception_handler(Refused)
    async def refused(_, exc: Refused):
        return JSONResponse({"error": {"code": "SY/530", "message": {"lang": "en", "value": exc.message}}}, exc.status, exc.headers)

    @app.api_route("/sap/opu/odata/sap/{service}/{entity:path}", methods=["GET", "POST"])
    async def odata(service: str, entity: str, request: Request):
        body = await request.json() if request.method == "POST" else None
        return app.state.sap.handle(request.method, service, entity, dict(request.query_params), request.headers, request.cookies, body)

    return app


@contextmanager
def serving(sap: SapStandIn | None = None) -> Iterator[tuple[FastAPI, str]]:
    """Runs the stand-in on a free port of this computer."""
    app = create_app(sap)
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="error"))
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    while not server.started:
        if not thread.is_alive():
            raise RuntimeError("The SAP stand-in did not start.")
        time.sleep(0.01)
    try:
        yield app, f"http://127.0.0.1:{port}"
    finally:
        server.should_exit = True
        thread.join(5)


def settings(url: str) -> dict:
    return {"url": url, "sales_organization": AREA[0], "distribution_channel": AREA[1], "division": AREA[2], "users": {
        login: {"user": user, "password": f"demo-{user.lower()}"} | ({"personnel": PERSONNEL[login]} if login in PERSONNEL else {})
        for login, user in SAP_USERS.items()}}


if __name__ == "__main__":
    if not Path("sap.json").exists():
        Path("sap.json").write_text(json.dumps(settings("http://localhost:8900"), indent=2) + "\n")
    uvicorn.run(create_app(), port=8900, log_level="warning")
