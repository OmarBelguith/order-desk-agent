"""Against a real Odoo 19 filled by scripts/odoo_up.sh. Runs only when ORDERDESK_TEST_ODOO is set to its address."""

import json
import os
import uuid
from datetime import date, timedelta
from decimal import Decimal as D
from pathlib import Path

import pytest

from orderdesk.demo import catalog
from orderdesk.domain import OrderLine, SalesOrder
from orderdesk.erp.base import ERPDenied
from orderdesk.erp.memory import MemoryErps
from orderdesk.erp.odoo import OdooErps
from orderdesk.scorecard import compare

URL = os.environ.get("ORDERDESK_TEST_ODOO")
pytestmark = pytest.mark.skipif(not URL, reason="needs a running Odoo")
READER = catalog.READER["login"]


@pytest.fixture(scope="module")
def odoo():
    return OdooErps(URL, "kranich", json.loads(Path("erp-keys.json").read_text()))


def order() -> SalesOrder:
    return SalesOrder(customer_number="10014", po_number="LIVE-1", delivery_date=date.today() + timedelta(days=9), address_code="10014-2",
                      lines=[OrderLine(sku="SK-0933-0840-ZN", quantity=D(400), unit_price=D("0.0990")),
                             OrderLine(sku="MU-0934-0800-ZN", quantity=D(500), unit_price=D("0.0280"))])


def test_odoo_and_the_memory_erp_tell_the_same_story(odoo):
    """The evals run against the memory ERP, so it has to answer exactly like the real one."""
    a, b = odoo.as_user(READER), MemoryErps().as_user(READER)
    assert sorted(a.articles(), key=lambda x: x.sku) == sorted(b.articles(), key=lambda x: x.sku)
    theirs = {c.number: c for c in a.customers()}
    for c in b.customers():
        assert theirs[c.number].model_dump(exclude={"contacts"}) == c.model_dump(exclude={"contacts"})
        assert set(theirs[c.number].contacts) == set(c.contacts)
        assert a.credit(c.number, []).limit == b.credit(c.number, []).limit
        for x in b.articles():
            assert a.price(c.number, x.sku, D(1)) == b.price(c.number, x.sku, D(1)), (c.number, x.sku)
    assert all(a.stock(x.sku) == b.stock(x.sku) for x in b.articles())


def test_an_order_comes_back_as_it_was_written(odoo):
    origin = f"test:{uuid.uuid4()}"
    odoo.as_user("jonas@kranich.example").create_order(order(), origin)
    stored = odoo.as_user(READER).find_by_origin(origin)
    assert compare(order(), stored)["same"] and stored.created_by == "jonas@kranich.example"


@pytest.mark.parametrize("login", ["mara@kranich.example", "audit@kranich.example", READER])
def test_odoo_itself_refuses_people_without_the_right(odoo, login):
    origin = f"test:{uuid.uuid4()}"
    with pytest.raises(ERPDenied):
        odoo.as_user(login).create_order(order(), origin)
    assert odoo.as_user(READER).find_by_origin(origin) is None
