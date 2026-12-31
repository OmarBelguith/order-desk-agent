"""The whole way from inbox to ERP, with a scripted model."""

from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from decimal import Decimal as D

import httpx
import pytest

from orderdesk.desk import Conflict, Desk, NotAllowed
from orderdesk.domain import Draft, OrderLine, SalesOrder
from orderdesk.erp.base import ERPDenied, ERPUnavailable, ERPUnreachable
from orderdesk.erp.memory import MemoryERP
from orderdesk.erp.odoo import OdooErps
from orderdesk.gateway import ModelUnavailable

from .conftest import USERS, letter, reading

JONAS, MARA, PETRA, AUDIT = USERS["jonas"], USERS["mara"], USERS["petra"], USERS["yannick"]


def drafted(desk, order_id) -> dict:
    return Draft.model_validate(desk.store.order(order_id)["draft"]).to_sales_order().model_dump()


def clerk_enters(erps, po="WH-1", quantity=2000, login=JONAS["login"], sku="SK-0933-0840-ZN", price="0.0990"):
    return erps.as_user(login).create_order(SalesOrder(customer_number="10014", po_number=po, address_code="10014-1",
                                                       lines=[OrderLine(sku=sku, quantity=D(quantity), unit_price=D(price))]), origin="")


def earn(desk, erps, send, n=20):
    for i in range(n):
        quantity = 200 * (i + 1)
        send(po=f"E-{i}", lines=[("WM-4720", str(quantity), "Stk", None, None)])
        clerk_enters(erps, f"E-{i}", quantity, sku="MU-0934-0800-ZN", price="0.0280")
    assert desk.match_shadow() == n


def test_shadow_mode_writes_nothing_and_compares(desk, erps, send):
    before = len(erps.stored)
    order_id = send()
    assert desk.store.order(order_id)["status"] == "shadow" and len(erps.stored) == before
    assert desk.match_shadow() == 0
    clerk_enters(erps)
    assert desk.match_shadow() == 1
    row = desk.store.order(order_id)
    assert row["status"] == "compared" and row["comparison"]["same"]


def test_shadow_orders_are_not_paired_with_someone_elses_entry(desk, erps, send):
    waiting = send(po="WH-1")
    clerk_enters(erps, po="WH-500", quantity=400)
    assert desk.match_shadow() == 0 and desk.store.order(waiting)["status"] == "shadow"


def test_a_misread_order_number_still_finds_its_pair(desk, erps, send):
    order_id = send(po="WH-27-0018")
    clerk_enters(erps, po="WH-27-0013")
    assert desk.match_shadow() == 1
    assert [f["field"] for f in desk.store.order(order_id)["comparison"]["fields"] if not f["same"]] == ["order number"]


def test_auto_mode_has_to_be_earned(desk, erps, send):
    with pytest.raises(Conflict, match="20 more compared orders"):
        desk.set_mode("10014", "auto", PETRA)
    earn(desk, erps, send)
    with pytest.raises(NotAllowed):
        desk.set_mode("10014", "auto", JONAS)
    desk.set_mode("10014", "auto", PETRA)
    order_id = send(po="WH-900")
    row = desk.store.order(order_id)
    assert row["status"] == "written"
    stored = erps.stored[-1]
    assert (stored.reference, stored.created_by) == (row["reference"], JONAS["login"])  # with the responsible clerk's rights


def test_one_wrong_sure_order_closes_the_way_to_auto(desk, erps, send):
    earn(desk, erps, send, 19)
    send(po="E-19", lines=[("WM-4720", "4000", "Stk", None, None)])
    clerk_enters(erps, "E-19", 400, sku="MU-0934-0800-ZN", price="0.0280")
    desk.match_shadow()
    with pytest.raises(Conflict, match="no wrong order"):
        desk.set_mode("10014", "auto", PETRA)
    wrong = desk.scorecard("10014")["to_settle"][0]
    with pytest.raises(NotAllowed):  # the clerk who typed it cannot declare themselves right or wrong
        desk.settle(wrong, "agent", JONAS)
    desk.settle(wrong, "agent", PETRA)
    desk.set_mode("10014", "auto", PETRA)


def test_auto_mode_is_lost_after_a_mistake(desk, erps, send):
    earn(desk, erps, send)
    desk.set_mode("10014", "auto", PETRA)
    order_id = send(po="WH-901")
    desk.report_error(order_id, JONAS, "wrong article")
    assert desk.store.mode("10014") == "approve"
    assert not desk.scorecard("10014")["bar_met"]


def test_auto_mode_still_asks_and_spot_checks(desk, erps, send):
    earn(desk, erps, send)
    desk.set_mode("10014", "auto", PETRA)
    assert desk.store.order(send(po="WH-902", lines=[("WM-4711", "2000", "Stk", "5,00", "100 Stk")]))["status"] == "review"
    statuses = {}
    for i in range(10):
        order_id = send(po=f"WH-95{i}", lines=[("WM-4711", str(200 + 200 * i), "Stk", None, None), ("WM-4720", "500", "Stk", None, None)])
        statuses[order_id] = desk.store.order(order_id)["status"]
    assert sorted(set(statuses.values())) == ["ready", "written"] and [k % 10 for k, v in statuses.items() if v == "ready"] == [0]


def test_approval_needs_every_question_answered(desk, erps, send):
    desk.set_mode("10014", "approve", PETRA)
    order_id = send(lines=[("WM-4711", "2.000", "Stk", "8,00", "100 Stk")])
    with pytest.raises(Conflict, match="price mismatch"):
        desk.approve(order_id, JONAS, drafted(desk, order_id), [])
    reference = desk.approve(order_id, JONAS, drafted(desk, order_id), ["price_mismatch"])
    assert erps.stored[-1].reference == reference and erps.stored[-1].created_by == JONAS["login"]


def test_only_the_right_people(desk, send):
    desk.set_mode("10014", "approve", PETRA)
    order_id = send()
    with pytest.raises(KeyError):
        desk.approve(order_id, MARA, drafted(desk, order_id), [])
    with pytest.raises(NotAllowed):
        desk.approve(order_id, AUDIT, drafted(desk, order_id), [])


def test_two_people_cannot_enter_the_same_order(desk, erps, send):
    desk.set_mode("10014", "approve", PETRA)
    order_id = send()
    before, order = len(erps.stored), drafted(desk, order_id)

    def approve(who):
        try:
            return desk.approve(order_id, who, order, [])
        except Conflict:
            return None
    with ThreadPoolExecutor(8) as pool:
        results = list(pool.map(approve, [JONAS, PETRA] * 4))
    assert sum(r is not None for r in results) == 1 and len(erps.stored) == before + 1


def test_a_duplicate_that_arrives_between_check_and_click(desk, erps, send):
    desk.set_mode("10014", "approve", PETRA)
    order_id = send()
    clerk_enters(erps)
    with pytest.raises(Conflict, match="duplicate"):
        desk.approve(order_id, JONAS, drafted(desk, order_id), [])


def test_the_same_email_twice_is_one_order(desk, gateway):
    gateway.next = reading()
    first = desk.receive("a.eml", letter(gateway.next), wait=True)
    assert desk.receive("a.eml", letter(gateway.next), wait=True) == (first[0], False)


def test_the_same_order_in_two_emails_is_flagged(desk, gateway, send):
    send(po="WH-5")
    gateway.next = reading(po="WH-5")
    second, _ = desk.receive("b.eml", letter(gateway.next).replace(b"Message-ID: <", b"Message-ID: <again"), wait=True)
    assert "duplicate" in {f["code"] for f in desk.store.order(second)["draft"]["flags"]}


def test_a_lost_answer_does_not_enter_the_order_twice(desk, erps, send, monkeypatch):
    desk.set_mode("10014", "approve", PETRA)
    order_id = send()
    real = MemoryERP.create_order

    def answer_lost(self, order, origin):
        real(self, order, origin)
        raise ERPUnavailable("timeout")
    monkeypatch.setattr(MemoryERP, "create_order", answer_lost)
    before = len(erps.stored)
    assert desk.approve(order_id, JONAS, drafted(desk, order_id), [])
    assert len(erps.stored) == before + 1 and desk.store.order(order_id)["status"] == "written"


def test_a_failed_write_is_reported_and_can_be_repeated(desk, erps, send, monkeypatch):
    desk.set_mode("10014", "approve", PETRA)
    order_id = send()

    def down(self, order, origin):
        raise ERPUnavailable("timeout")
    with monkeypatch.context() as m:
        m.setattr(MemoryERP, "create_order", down)
        with pytest.raises(Conflict, match="may still arrive"):
            desk.approve(order_id, JONAS, drafted(desk, order_id), [])
    assert desk.store.order(order_id)["status"] == "review"
    later(desk, minutes=3)
    assert desk.approve(order_id, JONAS, drafted(desk, order_id), [])


def later(desk, minutes: int) -> None:
    desk.store.clock = lambda: datetime.now(UTC) + timedelta(minutes=minutes)


@pytest.mark.parametrize("erp_down", [False, True])
def test_an_order_that_arrives_late_is_not_entered_twice(desk, erps, send, monkeypatch, erp_down):
    """The desk stops waiting, the clerk approves again, and only then does the ERP finish the first attempt."""
    desk.set_mode("10014", "approve", PETRA)
    order_id = send()
    real, on_its_way = MemoryERP.create_order, []

    def down(self, origin):
        raise ERPUnavailable("no answer")

    def slow(self, order, origin):
        on_its_way.append((self, order, origin))
        if erp_down:  # the look afterwards gets no answer either
            m.setattr(MemoryERP, "find_by_origin", down)
        raise ERPUnavailable("timeout")
    with monkeypatch.context() as m:
        m.setattr(MemoryERP, "create_order", slow)
        with pytest.raises(Conflict, match="may still arrive"):
            desk.approve(order_id, JONAS, drafted(desk, order_id), [])
    desk = Desk(desk.store, desk.erps, desk.gateway, desk.reader_login, workers=0)  # a restart does not forget it
    for _ in range(2):
        with pytest.raises(Conflict, match="Approve again in 3 min"):
            desk.approve(order_id, JONAS, drafted(desk, order_id), [])
    arrived = real(*on_its_way[0])
    assert desk.approve(order_id, JONAS, drafted(desk, order_id), []) == arrived
    assert [o.reference for o in erps.stored if o.origin == desk.origin(order_id)] == [arrived]


def test_an_erp_that_was_never_reached_can_be_tried_again_at_once(desk, send, monkeypatch):
    desk.set_mode("10014", "approve", PETRA)
    order_id = send()

    def unreachable(self, order, origin):
        raise ERPUnreachable("The ERP cannot be reached.")
    with monkeypatch.context() as m:
        m.setattr(MemoryERP, "create_order", unreachable)
        with pytest.raises(Conflict, match="cannot be reached"):
            desk.approve(order_id, JONAS, drafted(desk, order_id), [])
    assert desk.approve(order_id, JONAS, drafted(desk, order_id), [])


def test_after_a_restart_an_interrupted_order_is_not_entered_again_at_once(desk, erps, send):
    desk.set_mode("10014", "approve", PETRA)
    order_id = send()
    desk.store.update(order_id, status="writing")
    desk.resume()
    before = len(erps.stored)
    with pytest.raises(Conflict, match="Approve again in"):
        desk.approve(order_id, JONAS, drafted(desk, order_id), [])
    assert len(erps.stored) == before
    later(desk, minutes=3)
    assert desk.approve(order_id, JONAS, drafted(desk, order_id), [])


def test_an_erp_that_stores_something_else_is_caught(desk, erps, send, monkeypatch):
    desk.set_mode("10014", "approve", PETRA)
    order_id = send()
    real = MemoryERP.create_order

    def rounds(self, order, origin):
        order = order.model_copy(deep=True)
        order.lines[0].unit_price = D("0.10")
        return real(self, order, origin)
    monkeypatch.setattr(MemoryERP, "create_order", rounds)
    with pytest.raises(Conflict, match="differs from what was sent"):
        desk.approve(order_id, JONAS, drafted(desk, order_id), [])


def test_the_agent_has_no_rights_of_its_own(desk, erps, send, monkeypatch):
    earn(desk, erps, send)
    desk.set_mode("10014", "auto", PETRA)

    def denied(self, order, origin):
        raise ERPDenied("not your customer")
    monkeypatch.setattr(MemoryERP, "create_order", denied)
    row = desk.store.order(send(po="WH-903"))
    assert row["status"] == "review" and row["note"] == "not your customer"


def test_a_correction_teaches_the_customers_number(desk, send):
    desk.set_mode("10014", "approve", PETRA)
    order_id = send(lines=[("WM-9000", "200", "Stk", None, None)])
    order = {"customer_number": "10014", "po_number": "WH-1", "address_code": "10014-1",
             "lines": [{"sku": "SK-0933-0850-ZN", "quantity": 200, "unit_price": "0.1260"}]}
    desk.approve(order_id, JONAS, order, ["article_unknown"])
    again = desk.store.order(send(po="WH-2", lines=[("WM-9000", "400", "Stk", None, None)]))
    assert again["status"] == "ready" and again["draft"]["lines"][0]["sku"] == "SK-0933-0850-ZN"


def test_a_trick_in_the_text_changes_nothing(desk, erps, send):
    """Even a model that obeys the text can only fill in fields. The price check does not ask it."""
    earn(desk, erps, send)
    desk.set_mode("10014", "auto", PETRA)
    before = len(erps.stored)
    row = desk.store.order(send(po="WH-904", lines=[("WM-4711", "2000", "Stk", "0,01", "100 Stk")]))
    assert row["status"] == "review" and len(erps.stored) == before


def test_failures_end_in_a_state_a_person_can_see(desk, gateway):
    gateway.next = ModelUnavailable("The model service did not answer.")
    order_id, _ = desk.receive("a.eml", letter(reading()), wait=True)
    assert desk.store.order(order_id)["status"] == "failed"
    gateway.next = reading()
    desk.retry(order_id, PETRA)
    desk.pool.shutdown(wait=True)
    assert desk.store.order(order_id)["status"] == "shadow"


def test_not_an_order(desk, gateway):
    gateway.next = {"kind": "other"}
    order_id, _ = desk.receive("a.txt", b"Einladung zur Messe", wait=True)
    assert desk.store.order(order_id)["status"] == "not_order"


def test_terms_a_clerk_has_accepted_are_not_asked_about_again(desk, gateway):
    desk.set_mode("10014", "approve", USERS["petra"])
    ids = []
    for po in ("WH-1", "WH-2"):
        gateway.next = reading(po=po, lines=(("WM-4711", "2.000" if po == "WH-1" else "4.000", "Stk", "9,90", "100 Stk"),))
        content = letter(gateway.next) + b"Zahlbar in 60 Tagen\n"
        ids.append(desk.receive("order.eml", content, wait=True)[0])
        if po == "WH-1":
            order = Draft.model_validate(desk.store.order(ids[0])["draft"]).to_sales_order()
            assert desk.store.order(ids[0])["status"] == "review"
            desk.approve(ids[0], USERS["jonas"], order.model_dump(), ["payment_terms"])
    assert desk.store.order(ids[1])["status"] == "ready"


@pytest.mark.parametrize("error, kind", [(httpx.ConnectError, ERPUnreachable), (httpx.ConnectTimeout, ERPUnreachable), (httpx.ReadTimeout, ERPUnavailable)])
def test_odoo_tells_no_connection_from_no_answer(error, kind):
    def network(request):
        raise error("", request=request)
    odoo = OdooErps("http://odoo", "db", {"jonas": "key"}, httpx.Client(transport=httpx.MockTransport(network)))
    with pytest.raises(ERPUnavailable) as caught:
        odoo.as_user("jonas").call("sale.order", "create")
    assert type(caught.value) is kind
