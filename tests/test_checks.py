"""Each check on its own: one thing wrong, one question asked."""

from datetime import date, timedelta

import pytest

from orderdesk.checks import build_draft, terms_key
from orderdesk.demo import catalog
from orderdesk.domain import ReadOrder, Severity
from orderdesk.erp.memory import MemoryErps
from orderdesk.intake import open_email

from .conftest import letter, reading

ALIASES = {c["number"]: c["aliases"] for c in catalog.CUSTOMERS}
SOON = (date.today() + timedelta(days=20)).strftime("%d.%m.%Y")


def blocks(read: dict, sender="einkauf@windhof-metallbau.example", document: bytes | None = None, waiting=()) -> set[str]:
    erp = MemoryErps().as_user(catalog.READER["login"])
    draft = build_draft(ReadOrder.model_validate(read), open_email(document or letter(read, sender)), erp, ALIASES, date.today(), list(waiting))
    return {f.code for f in draft.flags if f.severity is Severity.BLOCK}


def line(article="WM-4711", quantity="2.000", unit="Stk", price="9,90", basis="100 Stk"):
    return (article, quantity, unit, price, basis)


def test_a_good_order_raises_nothing():
    assert blocks(reading(delivery_date=SOON)) == set()


@pytest.mark.parametrize("change, code", [
    ({"lines": [line(price="9,00")]}, "price_mismatch"),
    ({"lines": [line(price="99,00")]}, "price_mismatch"),
    ({"lines": [line(basis="1000 Stk")]}, "price_mismatch"),
    ({"lines": [line(quantity="40.000")]}, "quantity_unusual"),
    ({"lines": [line(quantity="10", unit=None)]}, "unit_missing"),
    ({"lines": [line(unit="Rollen")]}, "unit_unknown"),
    ({"lines": [line(quantity="")]}, "quantity_unreadable"),
    ({"lines": [line(quantity="0")]}, "quantity_unreadable"),
    ({"lines": [line(article="WM-9999")]}, "article_unknown"),
    ({"lines": [line(), line()]}, "article_twice"),
    ({"lines": []}, "no_lines"),
    ({"delivery_date": "01.02.2024"}, "date_past"),
    ({"delivery_date": "bald"}, "date_unreadable"),
    ({"currency": "USD"}, "currency"),
    ({"several_orders": True}, "several_orders"),
    ({"kind": "order_change"}, "not_an_order"),
    ({"special_instructions": ["Bitte mit Zeugnis 3.1"]}, "instruction"),
    ({"unsure": ["po_number"]}, "unsure"),
    ({"delivery_address": {"street": "Kaistraße 101", "postcode": "20457", "city": "Hamburg"}}, "address_unknown"),
    ({"order_total": "500,00", "lines": [line()]}, None),
])
def test_one_thing_wrong(change, code):
    assert blocks(reading(**{"delivery_date": SOON} | change)) == ({code} if code else set())


def test_a_line_sum_that_does_not_fit_is_noticed():
    read = reading()
    read["lines"][0]["line_total"] = "19,80"
    assert blocks(read) == {"sum_mismatch"}


def test_values_the_document_does_not_contain_are_noticed():
    read = reading()
    document = letter(read)
    read["lines"][0]["quantity"] = "3.000"
    assert blocks(read, document=document) == {"not_in_document"}


def test_a_line_the_model_skipped_is_noticed():
    read = reading(lines=[line(), line("WM-4720", "500", "Stk", "2,80")])
    document = letter(read)
    del read["lines"][1]
    assert blocks(read, document=document) == {"line_missed"}


def test_unknown_sender_with_a_known_letterhead():
    assert blocks(reading(customer_name="Windhof Metallbau GmbH"), sender="x@evil.example") == {"sender_unknown"}


def test_more_than_there_is():
    assert blocks(reading(lines=[("AN-0012-0100-ZN", "3.300", "Stk", None, None)])) == {"stock_short", "quantity_unusual"}


def test_credit_limit():
    read = reading(lines=[("SK-0933-0840-A2", "5.000", "Stk", None, None)])
    assert blocks(read, sender="bjoern@nordwind-solar.example") == {"credit_exceeded"}


def test_packs_become_pieces():
    erp = MemoryErps().as_user(catalog.READER["login"])
    read = reading(lines=[line(quantity="3", unit="VE", price="19,80", basis="VE")])
    draft = build_draft(ReadOrder.model_validate(read), open_email(letter(read)), erp, ALIASES, date.today())
    assert draft.clean and draft.lines[0].quantity == 600


# ---------- nothing changes without a word ----------

def _said(text: str, read: dict, aliases=ALIASES) -> dict:
    content = f"From: einkauf@windhof-metallbau.example\nSubject: Bestellung\n\n{text}\n".encode()
    draft = build_draft(ReadOrder.model_validate(read), open_email(content), MemoryErps(date.today()).as_user("orderdesk-reader@kranich.example"),
                        aliases, date.today())
    return {f.code: f.message for f in draft.flags if f.severity == "block"}


def test_payment_terms_the_model_left_out_are_asked_about_once():
    text = "WH-1\nWM-4711 2.000 Stk 9,90 100 Stk\nZahlungsziel 60 Tage netto"
    assert "Zahlungsziel 60 Tage netto" in _said(text, reading())["payment_terms"]
    text = "WH-1\nWM-4711 2.000 Stk 9,90 100 Stk\nZahlung 14 Tage 3 % Skonto, 45 Tage netto"
    assert "Zahlung 14 Tage 3 % Skonto, 45 Tage netto" in _said(text, reading())["payment_terms"]
    text = "WH-1\nWM-4711 2.000 Stk 9,90 100 Stk\nZahlungsziel 60 Tage netto"
    accepted = {**ALIASES, "10014": ALIASES["10014"] | {terms_key("Zahlungsziel 60 Tage netto"): "accepted"}}
    assert _said(text, reading(), accepted) == {}


def test_a_box_that_may_be_a_pack_or_a_carton_is_asked_about():
    lines = (("WM-4711", "3", "boxes", None, None),)
    assert "unit_ambiguous" in _said("WH-1\nWM-4711 3 boxes", reading(lines=lines))
    lines = (("WM-4711", "3", "VE", None, None),)
    assert _said("WH-1\nWM-4711 3 VE", reading(lines=lines)) == {}


def test_a_second_date_in_the_text_is_asked_about():
    first, second = date.today() + timedelta(days=20), date.today() + timedelta(days=50)
    text = f"WH-1\nWM-4711 2.000 Stk 9,90 100 Stk\n1.000 am {first:%d.%m.%Y}, 1.000 am {second:%d.%m.%Y}"
    assert second.isoformat() in _said(text, reading(delivery_date=f"{first:%d.%m.%Y}"))["other_dates"]


def test_a_price_just_off_the_agreed_one_is_not_quietly_replaced():
    for price, asked in (("0,0990", False), ("0,0994", True), ("0,099", False)):
        said = _said(f"WH-1\nWM-4711 2.000 Stk {price}", reading(lines=(("WM-4711", "2.000", "Stk", price, None),)))
        assert ("price_mismatch" in said) is asked, price


def test_two_quantities_that_do_not_agree_are_asked_about():
    lines = (("WM-4711", "3000", "Stück", None, None),)
    assert "quantity_conflict" in _said("WH-1\nWM-4711: 3000 Stück (= 2 Kartons)", reading(lines=lines))
    for row in ("WM-4711: 4000 Stück (= 2 Kartons)", "WM-4711: 4000 Stück, 20 VE je 200 Stück", "WM-4711 4000 Stück 9,90 / 100 St"):
        assert _said(f"WH-1\n{row}", reading(lines=(("WM-4711", "4000", "Stück", None, None),))) == {}, row


def test_a_correction_further_down_is_pointed_out():
    lines = (("WM-4711", "2000", "Stück", None, None),)
    assert "correction" in _said("WH-1\nWM-4711 2000 Stück\nGruß\n\nAch nee, doch 4000, nicht 2000.", reading(lines=lines))


def test_another_site_named_in_the_text_is_not_overlooked():
    lines = (("WM-4711", "2000", "Stück", None, None),)
    assert "address_unknown" in _said("WH-1\nWM-4711 2000 Stück\nbitte ins Werk 2", reading(lines=lines))
