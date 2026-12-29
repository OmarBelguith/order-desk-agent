import json
from datetime import date

import pytest

from orderdesk.demo import catalog
from orderdesk.desk import Desk
from orderdesk.erp.memory import MemoryErps
from orderdesk.gateway import Reply
from orderdesk.store import Store

USERS = {u["name"].split()[0].lower(): u for u in catalog.CLERKS}


class FakeGateway:
    """Answers with whatever the test put in `next`."""

    model = "fake"

    def __init__(self):
        self.next: dict = {}
        self.seen: list = []

    def complete(self, messages, schema_name, schema, model=None):
        self.seen.append(messages)
        if isinstance(self.next, Exception):
            raise self.next
        return Reply(json.dumps(self.next), "fake", 0.001, 5)


def reading(po="WH-1", lines=(("WM-4711", "2.000", "Stk", "9,90", "100 Stk"),), **more) -> dict:
    return {"kind": "order", "decimal_style": "comma", "po_number": po, "delivery_date": None,
            "lines": [dict(zip(("customer_article", "quantity", "unit", "unit_price", "price_basis"), x)) for x in lines]} | more


def letter(read: dict, sender="einkauf@windhof-metallbau.example") -> bytes:
    """An email whose text contains everything the reading claims to have copied."""
    rows = "\n".join(" ".join(str(v) for v in line.values() if isinstance(v, str)) for line in read["lines"])
    return f"From: {sender}\nSubject: Bestellung\nMessage-ID: <{read['po_number']}-{len(rows)}@x>\n\n{read['po_number']} {read['delivery_date'] or ''}\n{rows}\n".encode()


@pytest.fixture
def store(tmp_path):
    return Store(f"sqlite:///{tmp_path}/desk.db")


@pytest.fixture
def erps():
    return MemoryErps(date.today())


@pytest.fixture
def gateway():
    return FakeGateway()


@pytest.fixture
def desk(store, erps, gateway):
    for c in catalog.CUSTOMERS:
        for code, sku in c["aliases"].items():
            store.learn_alias(c["number"], code, sku, "import")
    return Desk(store, erps, gateway, catalog.READER["login"])


@pytest.fixture
def send(desk, gateway):
    def _send(read=None, sender="einkauf@windhof-metallbau.example", **more):
        gateway.next = read or reading(**more)
        return desk.receive("order.eml", letter(gateway.next, sender), wait=True)[0]
    return _send


__all__ = ["USERS", "letter", "reading"]
