"""The second reader may confirm a scan or stay silent. It never gets to change one."""

import builtins
from datetime import date

import pytest

from orderdesk.checks import build_draft
from orderdesk.demo import catalog
from orderdesk.domain import ReadOrder
from orderdesk.erp.memory import MemoryErps
from orderdesk.intake import Incoming, Part
from orderdesk.second_reader import SecondReader, page, unconfirmed

from .conftest import USERS, reading

HEAD = "Bestellnummer: WH-1\n\nLiefertermin: 15.01.2027\n\n"


def table(*rows) -> str:
    return "<table>\n<tr><th>Pos.</th><th>Menge 700</th></tr>\n" + "".join(
        "<tr>" + "".join(f"<td>{c}</td>" for c in row) + "</tr>\n" for row in rows) + "</table>"


ROWS = (("1", "WM-4711", "Schraube M8x40", "2.000 Stk"), ("2", "WM-4720", "Mutter M8", "1 700 Stk"))
GOOD = HEAD + table(*ROWS)


def read(lines=(("WM-4711", "2.000", "Stk", None, None), ("WM-4720", "1 700", "Stk", None, None)), **change) -> ReadOrder:
    return ReadOrder.model_validate(reading(po="WH-1", lines=lines, **{"delivery_date": "15.01.2027", **change}))


def test_two_readers_agree():
    assert unconfirmed(read(), [page(GOOD)]) == []


@pytest.mark.parametrize("order, doubt", [
    (read(lines=(("WM-4711", "2.000", "Stk", None, None),)), "a row that is on no line"),
    (read(lines=(("WM-4711", "2.000", "Stk", None, None), ("WM-4720", "700", "Stk", None, None))), "line 2"),
    (read(lines=(("WM-4711", "1 700", "Stk", None, None), ("WM-4720", "2.000", "Stk", None, None))), "line 1"),
    (read(lines=(("WM-4711", "2.000", "Karton", None, None), ("WM-4720", "1 700", "Stk", None, None))), "line 1"),
    (read(lines=(("WM-4711", "2.000", "Stk", None, None),) * 2), "line 2"),
    (read(lines=((None, "2.000", "Stk", None, None), ("WM-4720", "1 700", "Stk", None, None))), "line 1"),
    (read(lines=(("WM-4711", "1", "Stk", None, None), ("WM-4720", "1 700", "Stk", None, None))), "line 1"),
    (read(lines=(("WM-4711", "2.000", None, None, None), ("WM-4720", "1 700", "Stk", None, None))), "line 1"),
    (read(po_number=None), "no order number"),
    (read(delivery_date=None), "no delivery date"),
    (read(po_number="WH-7"), "the order number"),
    (read(delivery_date="16.01.2027"), "the delivery date"),
])
def test_any_difference_is_named(order, doubt):
    assert any(doubt in x for x in unconfirmed(order, [page(GOOD)])), unconfirmed(order, [page(GOOD)])


def test_a_page_without_a_table_confirms_nothing():
    assert unconfirmed(read(), [page(HEAD + "WM-4711 2.000 Stk\n\nWM-4720 1 700 Stk")])
    assert unconfirmed(read(), [])


def test_a_price_per_hundred_leaves_open_which_number_was_ordered():
    pages = [page(HEAD + table(("1", "WM-4711", "Schraube", "300 Stk", "9,90", "100 Stk")))]
    assert unconfirmed(read(lines=(("WM-4711", "100", "Stk", "9,90", "100 Stk"),)), pages) == ["line 1"]


def test_look_alike_signs_pass_only_where_they_cannot_mean_another_article():
    order = read(lines=(("SB-0125", "10", "Stk", None, None),))
    pages = [page(HEAD + table(("1", "S8-0125", "Scheibe", "10 Stk")))]
    assert unconfirmed(order, pages, known=["SB-0125", "SK-0933"]) == []
    assert unconfirmed(order, pages, known=["SB-0125", "S8-0125"]) == ["line 1"]


def flags(order: ReadOrder, second) -> dict[str, str]:
    incoming = Incoming("einkauf@windhof-metallbau.example", parts=[Part("scan.pdf", "application/pdf", b"", images=[b"picture"])])
    aliases = {c["number"]: c["aliases"] for c in catalog.CUSTOMERS}
    draft = build_draft(order, incoming, MemoryErps().as_user(catalog.READER["login"]), aliases, catalog_day(), second=second)
    return {f.code: f.message for f in draft.flags}


def catalog_day():
    return date(2027, 1, 4)


def test_only_an_agreement_takes_the_question_away():
    assert "image_unverified" in flags(read(), None)
    assert "image_unverified" in flags(read(), [])
    agreed = flags(read(), [page(GOOD)])
    assert "read_twice" in agreed and "image_unverified" not in agreed
    differs = flags(read(po_number="WH-7"), [page(GOOD)])
    assert "the order number" in differs["image_unverified"] and "read_twice" not in differs


def test_what_only_the_second_reader_sees_is_asked_about():
    assert "payment_terms" in flags(read(), [page(GOOD + "\n\nZahlbar in 60 Tagen")])


@pytest.mark.parametrize("second, status", [(lambda _: [page(GOOD)], "ready"), (lambda _: [], "review"), (None, "review")])
def test_in_the_desk(desk, gateway, monkeypatch, second, status):
    scan(desk, gateway, monkeypatch)
    desk.second_reader = second
    order_id, _ = desk.receive("scan.png", b"x", "einkauf@windhof-metallbau.example", wait=True)
    assert desk.store.order(order_id)["status"] == status


def test_a_broken_second_reader_leaves_the_question_and_a_trace(desk, gateway, monkeypatch):
    def broken(_):
        raise ValueError("no model file")
    scan(desk, gateway, monkeypatch)
    desk.second_reader = broken
    order_id, _ = desk.receive("scan.png", b"x", "einkauf@windhof-metallbau.example", wait=True)
    assert desk.store.order(order_id)["status"] == "review"
    assert any(e["action"] == "second reader failed" for e in desk.store.read_log(order_id=order_id))


def scan(desk, gateway, monkeypatch):
    desk.set_mode("10014", "approve", USERS["petra"])
    desk.today = catalog_day
    gateway.next = read().model_dump()
    incoming = Incoming("einkauf@windhof-metallbau.example", parts=[Part("scan.png", "image/png", b"x", images=[b"picture"])])
    monkeypatch.setattr("orderdesk.desk.reopened", lambda *_: incoming)


def test_switched_on_but_not_installed(monkeypatch):
    real = builtins.__import__

    def missing(name, *args, **kwargs):
        if name == "indra_ocr":
            raise ImportError(name)
        return real(name, *args, **kwargs)
    monkeypatch.setattr(builtins, "__import__", missing)
    with pytest.raises(RuntimeError, match="not installed"):
        SecondReader()
