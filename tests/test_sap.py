"""The SAP connector against the stand-in in orderdesk/demo/sap.py, over real HTTP. No SAP system was involved."""

import re
from datetime import date
from decimal import Decimal as D

import httpx
import pytest

from orderdesk.demo import catalog
from orderdesk.demo.sap import SapStandIn, serving, settings
from orderdesk.desk import Desk
from orderdesk.domain import Draft, OrderLine, SalesOrder
from orderdesk.erp.base import ERPDenied, ERPError, ERPUnavailable
from orderdesk.erp.memory import MemoryErps
from orderdesk.erp.sap import SapErps, SapSettings
from orderdesk.scorecard import compare

from .conftest import USERS, letter, reading

READER, JONAS, MARA = catalog.READER["login"], "jonas@kranich.example", "mara@kranich.example"
SALES_ORDER = "/API_SALES_ORDER_SRV/A_SalesOrder"


class Wire(httpx.HTTPTransport):
    """The network, which a test can cut after SAP has done its part."""

    def __init__(self):
        super().__init__()
        self.cut = lambda request: False
        self.seen: list[httpx.Request] = []

    def handle_request(self, request):
        self.seen.append(request)
        response = super().handle_request(request)
        if self.cut(request):
            response.read()
            response.close()
            raise httpx.ReadTimeout("cut", request=request)
        return response

    def written(self) -> int:
        return sum(r.method == "POST" and r.url.path.endswith(SALES_ORDER) for r in self.seen)


@pytest.fixture(scope="module")
def server():
    with serving() as running:
        yield running


@pytest.fixture
def stand_in(server):
    server[0].state.sap = SapStandIn()
    return server[0].state.sap


@pytest.fixture
def wire():
    return Wire()


@pytest.fixture
def sap(server, stand_in, wire):
    return SapErps(SapSettings(**settings(server[1])), wire)


def order(**more) -> SalesOrder:
    return SalesOrder(**{"customer_number": "10014", "po_number": "WH-1", "delivery_date": date(2027, 3, 29), "address_code": "10014-2", "lines": [
        OrderLine(sku="SK-0933-0840-ZN", quantity=D(400), unit_price=D("0.0990")),
        OrderLine(sku="SB-0125-0840-ZN", quantity=D(1), unit_price=D("0.0105"))]} | more)


@pytest.mark.parametrize("links", [True, False])
def test_sap_and_the_memory_erp_tell_the_same_story(sap, stand_in, links):
    stand_in.next_links = links  # without links to the next page, only the count tells that a list goes on
    a, b = sap.as_user(READER), MemoryErps().as_user(READER)
    assert sorted(a.articles(), key=lambda x: x.sku) == sorted(b.articles(), key=lambda x: x.sku)
    theirs = {c.number: c for c in a.customers()}
    assert set(theirs) == {c.number for c in b.customers()}
    for c in b.customers():
        assert theirs[c.number].model_dump(exclude={"contacts"}) == c.model_dump(exclude={"contacts"})
        assert set(theirs[c.number].contacts) == set(c.contacts)
        for mine, other in zip(a.orders(c.number), b.orders(c.number), strict=True):
            assert (mine.lines, mine.po_number, mine.created_on) == (other.lines, other.po_number, other.created_on)
        for sku in list(catalog.CUSTOMERS[0]["agreed"]) + ["AN-0012-0100-ZN"]:
            assert a.price(c.number, sku, D(1)) == b.price(c.number, sku, D(1)), (c.number, sku)
    assert all(a.stock(x.sku) == b.stock(x.sku) for x in b.articles())


def test_an_order_comes_back_as_it_was_written(sap):
    reference = sap.as_user(JONAS).create_order(order(), "orderdesk:ab12:1")
    stored = sap.as_user(READER).find_by_origin("orderdesk:ab12:1")
    assert compare(order(), stored)["same"] and stored.reference == reference and stored.created_by == JONAS
    assert sap.as_user(READER).find_by_origin("orderdesk:ab12:2") is None


@pytest.mark.parametrize("login", [MARA, "audit@kranich.example", READER])
def test_sap_itself_refuses_people_without_the_right(sap, login):
    sap.as_user(JONAS).create_order(order(), "x")  # a session of someone who may must not help the next person
    with pytest.raises(ERPDenied):
        sap.as_user(login).create_order(order(), "y")
    assert sap.as_user(READER).find_by_origin("y") is None


def test_an_unknown_person_or_a_wrong_password_gets_nothing(sap):
    with pytest.raises(ERPDenied):
        sap.as_user("nobody@kranich.example")
    sap.settings.users[JONAS].password = "wrong"
    with pytest.raises(ERPDenied):
        sap.as_user(JONAS).articles()


def test_nothing_is_written_when_sap_would_charge_something_else(sap, stand_in, wire):
    stand_in.discounts["10014", "SK-0933-0840-ZN"] = D(10)
    assert sap.as_user(JONAS).price("10014", "SK-0933-0840-ZN", D(400)) == D("0.0891")
    with pytest.raises(ERPError, match="SAP charges 0.0891"):
        sap.as_user(JONAS).create_order(order(), "x")
    assert wire.written() == 0


@pytest.mark.parametrize("more, message", [({"address_code": "10027-1"}, "address"), ({"po_number": "9" * 36}, "35"),
                                           ({"customer_number": "77"}, "77")])
def test_an_order_that_sap_cannot_keep_is_refused_before_writing(sap, wire, more, message):
    with pytest.raises(ERPError, match=message):
        sap.as_user(JONAS).create_order(order(**more), "x")
    assert wire.written() == 0


def test_an_expired_token_is_renewed_once(sap, stand_in, wire):
    jonas = sap.as_user(JONAS)
    jonas.create_order(order(), "x")
    stand_in.tokens.clear()
    jonas.create_order(order(), "y")
    assert len([o for o in jonas.orders("10014") if o.origin]) == 2


def test_a_quote_in_an_order_mark_stays_text(sap):
    sap.as_user(JONAS).create_order(order(), "x")
    assert sap.as_user(READER).find_by_origin("' or ExternalDocumentID ne '") is None


def test_packs_entered_by_a_clerk_are_counted_in_pieces(sap, stand_in):
    stand_in.save("JREUTER", {"SoldToParty": "10014", "to_Item": [
        {"Material": "SK-0933-0840-ZN", "RequestedQuantity": "3", "RequestedQuantityUnit": "PAC"}]})
    line = sap.as_user(READER).orders("10014")[-1].lines[0]
    assert (line.quantity, line.unit_price) == (D(600), D("0.0990"))


@pytest.mark.parametrize("pieces, passed", [(100000, True), (120000, False)])
def test_sap_checks_the_credit_itself(sap, pieces, passed):
    """15000 limit, 4210.50 owed: 9900.00 fits and 11880.00 does not. SAP shows neither of the first two numbers."""
    lines = [OrderLine(sku="SK-0933-0840-ZN", quantity=D(pieces), unit_price=D("0.0990"))]
    assert sap.as_user(READER).credit("10014", lines).passed is passed


def test_a_rejected_order_does_not_count(sap, stand_in):
    sap.as_user(JONAS).create_order(order(), "x")
    stand_in.rows["A_SalesOrder"][-1]["OverallSDDocumentRejectionSts"] = "C"
    assert sap.as_user(READER).find_by_origin("x") is None


def test_half_a_list_is_an_error(sap, stand_in):
    stand_in.page = 0
    with pytest.raises(ERPUnavailable, match="part of a list"):
        sap.as_user(READER).articles()


# ---------- the whole desk on SAP ----------

@pytest.fixture
def desk_on_sap(store, sap, gateway):
    for code, sku in catalog.CUSTOMERS[0]["aliases"].items():
        store.learn_alias("10014", code, sku, "import")
    desk = Desk(store, sap, gateway, READER)
    desk.set_mode("10014", "approve", USERS["petra"])
    return desk


def _receive(desk, gateway):
    gateway.next = reading()
    return desk.receive("order.eml", letter(gateway.next), wait=True)[0]


def _approve(desk, order_id):
    draft = Draft.model_validate(desk.store.order(order_id)["draft"])
    return desk.approve(order_id, USERS["jonas"], draft.to_sales_order().model_dump(mode="json"), [f.code for f in draft.flags if f.severity == "block"])


def test_an_email_becomes_an_order_in_sap(desk_on_sap, gateway, sap):
    order_id = _receive(desk_on_sap, gateway)
    reference = _approve(desk_on_sap, order_id)
    stored = sap.as_user(READER).find_by_origin(desk_on_sap.origin(order_id))
    assert stored.reference == reference and stored.created_by == JONAS and stored.lines[0].quantity == 2000


def test_an_article_sap_will_not_sell_is_a_question_and_not_a_failed_order(desk_on_sap, gateway, stand_in):
    stand_in.unpriced.add("SK-0933-0840-ZN")
    row = desk_on_sap.store.order(_receive(desk_on_sap, gateway))
    assert row["status"] == "review" and "erp_refused" in {f["code"] for f in row["draft"]["flags"]}


def test_a_lost_answer_does_not_enter_the_order_twice(desk_on_sap, gateway, sap, wire):
    order_id = _receive(desk_on_sap, gateway)
    wire.cut = lambda r: r.method == "POST" and r.url.path.endswith(SALES_ORDER)
    assert re.fullmatch(r"\d+", _approve(desk_on_sap, order_id))
    assert wire.written() == 1 and len([o for o in sap.as_user(READER).orders("10014") if o.origin]) == 1

