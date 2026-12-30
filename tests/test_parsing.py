from datetime import date
from decimal import Decimal as D

import pytest

from orderdesk.parsing import parse_date, parse_number, parse_price_basis, parse_unit


@pytest.mark.parametrize("text, style, value", [
    ("1.000", "comma", "1000"), ("1.000", "point", "1.000"), ("1.000", "unknown", None), ("1,000", "point", "1000"),
    ("1.234,50", "unknown", "1234.50"), ("1,234.50", "unknown", "1234.50"), ("1 500", "comma", "1500"), ("1\u202f500,5", "comma", "1500.5"),
    ("9,90", "unknown", "9.90"), ("0.099", "comma", "0.099"), ("0,125", "point", "0.125"), ("1.000.000", "unknown", "1000000"),
    ("EUR 12,50", "comma", "12.50"), ("200", "unknown", "200"), ("12.34.5", "comma", None), ("3 x 200", "comma", None),
    ("1,23.456", "unknown", None), ("", "comma", None), (None, "comma", None), ("zehn", "comma", None)])
def test_numbers(text, style, value):
    assert parse_number(text, style) == (None if value is None else D(value))


@pytest.mark.parametrize("text, value", [
    ("22.01.2027", date(2027, 1, 22)), ("22/01/27", date(2027, 1, 22)), ("2027-01-22", date(2027, 1, 22)), ("KW 3/2027", date(2027, 1, 22)),
    ("KW 3 2027", date(2027, 1, 22)), ("18 January 2027", date(2027, 1, 18)), ("January 18, 2027", date(2027, 1, 18)),
    ("5. März 2027", date(2027, 3, 5)), ("1er février 2027", date(2027, 2, 1)), ("31.02.2027", None), ("next Friday", None), ("KW 60/2027", None),
    ("", None), (None, None)])
def test_dates(text, value):
    assert parse_date(text) == value


@pytest.mark.parametrize("text, unit", [("Stk", "piece"), ("Stück", "piece"), ("VE", "pack"), ("boîtes", "pack"), ("Kartons", "carton"), ("100 St", "hundred"),
                                        ("1000 pcs", "thousand"), ("paires", "piece"), ("Rolle", None), ("Karton VE", None), (None, None)])
def test_units(text, unit):
    assert parse_unit(text) == unit


@pytest.mark.parametrize("text, pieces", [("100 Stk", 100), ("% Stk", 100), ("per 1,000", 1000), ("1.000 St", 1000), ("Stk", 1), (None, 1), ("37 Stk", None), ("Rolle", None)])
def test_price_basis(text, pieces):
    assert parse_price_basis(text) == pieces


@pytest.mark.parametrize("text, expected", [
    ("28.01.", date(2027, 1, 28)), ("20/01", date(2027, 1, 20)), ("28 Jan", date(2027, 1, 28)), ("le 22 janvier", date(2027, 1, 22)), ("KW 4", date(2027, 1, 29)),
    ("Tuesday 19 January", date(2027, 1, 19)), ("Tuesday 21 January", None), ("Dienstag, 21.01.2027", None),
    ("31 fevrier", None), ("28.12.", None), ("21.01.2026", date(2026, 1, 21)), ("8.8", None),
])
def test_a_date_without_a_year_is_the_next_one_to_come(text, expected):
    assert parse_date(text, date(2027, 1, 4)) == expected


def test_goods_named_as_the_unit_are_pieces():
    assert parse_unit("disques") == "piece" and parse_unit("VE Schrauben") == "pack" and parse_unit("Rollen") is None
