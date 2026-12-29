import pytest

from orderdesk.demo import catalog
from orderdesk.domain import ReadAddress, ReadLine, ReadOrder
from orderdesk.erp.memory import MemoryErps
from orderdesk.matching import conflicts, match_address, match_article, match_customer, suggest

ERP = MemoryErps().as_user(catalog.READER["login"])
ARTICLES, CUSTOMERS = ERP.articles(), {c.number: c for c in ERP.customers()}


def find(**line):
    return match_article(ReadLine(**line), ARTICLES, {"WM-4711": "SK-0933-0840-ZN"})


def test_numbers_match_however_they_are_written_and_in_whatever_column():
    for line in ({"supplier_article": "sk 0933 0840 zn"}, {"customer_article": "SK-0933-0840-ZN"}, {"customer_article": "WM 4711"},
                 {"supplier_article": "WM-4711"}, {"ean": "4099900001022"}):
        assert find(**line).article.sku == "SK-0933-0840-ZN"


def test_numbers_that_disagree_match_nothing():
    m = find(customer_article="WM-4711", supplier_article="SK-0933-0850-ZN")
    assert m.article is None and "different articles" in m.conflict


@pytest.mark.parametrize("text", ["Sechskantschraube M8x50 verzinkt", "Hex bolt M8x40 stainless A2", "Schraube DIN 912 M8x40", "Vis M10x40"])
def test_a_description_that_contradicts_the_number_is_noticed(text):
    assert find(supplier_article="SK-0933-0840-ZN", description=text).conflict


def test_every_article_agrees_with_itself():
    assert not [a.sku for a in ARTICLES if conflicts(a.description, a.description)]


def test_a_description_only_suggests():
    m = find(description="M8x40 hex bolts DIN 933 zinc plated")
    assert m.article is None and m.candidates[0].sku == "SK-0933-0840-ZN"


def test_discontinued_articles_are_not_suggested():
    assert "SK-0931-1080-ZN" not in [a.sku for a in suggest("Sechskantschraube DIN 931 M10x80 verzinkt", ARTICLES)]


def customer(sender="", **read):
    return match_customer(ReadOrder(kind="order", **read), sender, list(CUSTOMERS.values()))


def test_customer_hints_must_agree():
    assert customer("a@windhof-metallbau.example", customer_name="Windhof Metallbau").customer.number == "10014"
    clash = customer("a@windhof-metallbau.example", customer_name="Elektro Priemer GmbH")
    assert clash.customer is None and clash.conflict
    assert customer("a@somewhere.example", customer_name="Windhof Metalle").customer is None


@pytest.mark.parametrize("street, postcode, city, code", [
    ("Am alten Gleis 5", "21217", "Seevetal", "10014-2"), ("Werk 2, Am Alten Gleis 5", "21217", "Seevetal", "10014-2"),
    ("Gewerbestr. 18", "21079", "Hamburg", "10014-1"), (None, "21217", None, "10014-2"), ("Gewerbestraße 81", "21079", "Hamburg", None),
    ("Kaistraße 101", "20457", "Hamburg", None), (None, None, None, "10014-1")])
def test_addresses(street, postcode, city, code):
    found = match_address(ReadAddress(street=street, postcode=postcode, city=city), CUSTOMERS["10014"])
    assert (found.code if found else None) == code


@pytest.mark.parametrize("customer, read, code", [
    ("30025", {"street": "Forge Road"}, "30025-1"), ("30025", {"name": "Yard B", "street": "Canal Street"}, "30025-2"),
    ("30025", {"street": "12 Forge Road"}, None), ("30025", {"city": "Sheffield"}, None), ("30012", {"street": "Mill Lane"}, "30012-1"),
    ("10033", {"name": "Lager Heide"}, "10033-2"), ("10058", {"name": "Baustelle Halle", "street": "Messeplatz 1"}, "10058-2"),
    ("20011", {"name": "Atelier Sud de Mulhouse", "city": "Mulhouse"}, "20011-2"), ("10014", {"name": "Werk 3", "city": "Hamburg"}, None),
    ("10014", {"name": "Windhof Metallbau GmbH"}, "10014-1"),
])
def test_part_of_an_address_is_enough_when_it_fits_one(customer, read, code):
    found = match_address(ReadAddress(**read), CUSTOMERS[customer])
    assert (found and found.code) == code
