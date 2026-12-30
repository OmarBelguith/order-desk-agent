"""One test for each question the checks can ask, with the line it belongs to. Found missing by planting mistakes in the code (mutmut)."""

from datetime import date, timedelta
from decimal import Decimal

import pytest

from orderdesk.checks import DUPLICATE_DAYS, build_draft
from orderdesk.demo import catalog
from orderdesk.domain import OrderLine, ReadOrder, StoredOrder
from orderdesk.erp.memory import MemoryErps
from orderdesk.intake import open_email
from orderdesk.parsing import parse_number

from .conftest import letter, reading
from .test_checks import ALIASES, line

TODAY = date.today()
NUTS = ("WM-4720", "500", "Stk", "2,80", "100 Stk")


def day(ahead: int) -> str:
    return (TODAY + timedelta(days=ahead)).strftime("%d.%m.%Y")


def draft(read: dict, sender="einkauf@windhof-metallbau.example", waiting=(), document: bytes | None = None):
    erp = MemoryErps().as_user(catalog.READER["login"])
    return build_draft(ReadOrder.model_validate(read), open_email(document or letter(read, sender)), erp, ALIASES, TODAY, list(waiting))


def asked(read: dict, **more) -> set[tuple]:
    """Every question and note, but for the notes about a price or article that is merely new."""
    return {(f.code, f.severity.value, f.line) for f in draft(read, **more).flags if f.code not in {"price_absent", "first_time"}}


def second_line(**change) -> dict:
    """The mistake is on the second line, so that a question on the wrong line is noticed."""
    read = reading(lines=[NUTS, line()], delivery_date=day(20))
    read["lines"][1] |= change
    return read


@pytest.mark.parametrize("change, code", [
    ({"unit_price": "9,90 / 8,90"}, "price_unreadable"),
    ({"price_basis": "Rolle"}, "price_unreadable"),
    ({"unit_price": "9,00"}, "price_mismatch"),
    ({"quantity": "2,5", "unit_price": None, "price_basis": None}, "quantity_unreadable"),
    ({"quantity": ""}, "quantity_unreadable"),
    ({"quantity": "-2.000"}, "quantity_unreadable"),
    ({"quantity": "2.000-"}, "quantity_unreadable"),
    ({"quantity": "10", "unit": None}, "unit_missing"),
    ({"unit": "Rollen"}, "unit_unknown"),
    ({"quantity": "30.200"}, "quantity_unusual"),
    ({"supplier_article": "SK-0933-1040-ZN"}, "article_conflict"),
    ({"customer_article": "WM-9999"}, "article_unknown"),
    ({"line_total": "19,80"}, "sum_mismatch"),
    ({"delivery_date": day(30)}, "split_delivery"),
    ({"delivery_date": day(400)}, "date_far"),
    ({"delivery_date": "01.02.2024"}, "date_past"),
    ({"unsure": ["quantity"]}, "unsure"),
])
def test_a_question_names_its_line(change, code):
    assert (code, "block", 1) in asked(second_line(**change))
    assert {f[2] for f in asked(second_line(**change))} == {1}


def test_limits_are_where_they_should_be():
    assert asked(second_line(quantity="30.000")) == set()  # five times the usual 6,000 is still fine
    assert asked(second_line(quantity="1", unit_price=None, price_basis=None, unit="Stk")) == {("broken_pack", "note", 1)}
    assert asked(second_line() | {"delivery_date": day(0)}) == set()
    assert asked(second_line() | {"delivery_date": day(365)}) == set()
    assert asked(second_line() | {"delivery_date": day(366)}) == {("date_far", "block", None)}


def test_notes_do_not_stop_an_order():
    assert asked(second_line() | {"delivery_date": None, "po_number": None}) == {("po_number_missing", "note", None)}
    assert asked(second_line() | {"delivery_date": "sofort"}) == {("date_asap", "note", None)}


def test_an_article_that_is_no_longer_sold():
    codes = asked(reading(lines=[NUTS, ("SK-0931-1080-ZN", "100", "Stk", None, None)]))
    assert ("article_discontinued", "block", 1) in codes


@pytest.mark.parametrize("quantity, unit, price, basis", [
    ("20", "Hundert", "9,90", "100 Stk"), ("2", "Tsd", "99,00", "Tsd"), ("1", "Karton", "198,00", "Karton"), ("10", "VE", "19,80", None),
    ("2.000", None, "9,90", "Hundert")])
def test_every_unit_gives_the_same_2000_pieces(quantity, unit, price, basis):
    d = draft(reading(lines=[line(quantity=quantity, unit=unit, price=price, basis=basis)]))
    assert d.clean and (d.lines[0].quantity, d.lines[0].asked_price) == (2000, Decimal("0.099"))


def test_hints_that_name_two_customers():
    d = draft(reading(customer_name="Käfer & Sohn Maschinenbau KG"))
    assert d.customer_number is None and "customer_unknown" in {f.code for f in d.flags}
    assert "different customers" in next(f.message for f in d.flags if f.code == "customer_unknown")
    assert "customer_unknown" in {f.code for f in draft(reading(), sender="who@nobody.example").flags}


@pytest.mark.parametrize("total, code", [("212,00", None), ("212,02", None), ("252,28", None), ("254,40", None), ("212,03", "total_mismatch"), ("230,00", "total_mismatch")])
def test_the_total_has_to_fit_with_or_without_tax(total, code):
    read = second_line(line_total="198,00") | {"order_total": total}
    read["lines"][0]["line_total"] = "14,00"
    assert {f[0] for f in asked(read)} == ({code} if code else set())


def test_a_date_for_one_line_is_not_quietly_used_for_all():
    read = second_line(delivery_date=day(30)) | {"delivery_date": None}
    assert asked(read) == {("split_delivery", "block", 1)}
    read["lines"][0]["delivery_date"] = day(30)
    assert asked(read) == set() and draft(read).delivery_date == TODAY + timedelta(days=30)


@pytest.mark.parametrize("days, number, quantity, code", [
    (3, "X-1", 2000, "duplicate_content"), (DUPLICATE_DAYS, "X-1", 2000, "duplicate_content"), (DUPLICATE_DAYS + 1, "X-1", 2000, None),
    (3, "X-1", 1000, None), (300, "wh 1", 1000, "duplicate")])
def test_an_order_that_came_before(days, number, quantity, code):
    """The earlier order holds the article on two lines, which adds up to the same thing."""
    half = OrderLine(sku="SK-0933-0840-ZN", quantity=Decimal(quantity) / 2, unit_price=Decimal("0.099"))
    before = StoredOrder(reference="S1", customer_number="10014", po_number=number, created_on=TODAY - timedelta(days=days), lines=[half, half])
    assert {f[0] for f in asked(reading(), waiting=[before])} == ({code} if code else set())
    someone_else = before.model_copy(update={"customer_number": "10027"})
    assert asked(reading(), waiting=[someone_else]) == set()


@pytest.mark.parametrize("text, number", [
    ("-200", -200), ("200-", -200), ("− 1.000", -1000), ("EUR -9,90", Decimal("-9.90")), ("10,-", 10), ("10,--", 10), ("9,90", Decimal("9.90"))])
def test_a_minus_is_not_lost(text, number):
    assert parse_number(text, "comma") == number
