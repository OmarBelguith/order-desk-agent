import asyncio
import json

import pytest
from mcp import Client

from orderdesk.mcp_server import read_server, write_server

from .conftest import USERS


def call(server, tool, **arguments):
    async def go():
        async with Client(server) as client:
            r = await client.call_tool(tool, arguments)
            if r.is_error:
                return True, r.content[0].text
            return False, r.structured_content["result"] if r.structured_content else json.loads(r.content[0].text)
    return asyncio.run(go())


def tools(server):
    async def go():
        async with Client(server) as client:
            return {t.name: t.annotations.read_only_hint for t in (await client.list_tools()).tools}
    return asyncio.run(go())


@pytest.fixture
def waiting(desk, send):
    desk.set_mode("10014", "approve", USERS["petra"])
    return send


def test_reading_and_writing_are_apart(desk):
    assert set(tools(read_server(desk, USERS["jonas"])).values()) == {True}
    assert tools(write_server(desk, USERS["jonas"])) == {"enter_order": False, "reject_order": False}


def test_an_order_is_entered_once(desk, erps, waiting):
    order_id, before = waiting(), len(erps.stored)
    server = write_server(desk, USERS["jonas"])
    error, first = call(server, "enter_order", order_id=order_id)
    assert not error and first["entered_now"]
    assert call(server, "enter_order", order_id=order_id) == (False, {"erp_reference": first["erp_reference"], "entered_now": False})
    assert len(erps.stored) == before + 1


def test_open_questions_and_foreign_orders_are_refused(desk, erps, waiting):
    asked = waiting(lines=[("WM-4711", "2.000", "Stk", "8,00", "100 Stk")])
    before = len(erps.stored)
    error, text = call(write_server(desk, USERS["jonas"]), "enter_order", order_id=asked)
    assert error and "agreed price" in text
    for server, tool in ((write_server(desk, USERS["mara"]), "enter_order"), (read_server(desk, USERS["mara"]), "get_order")):
        assert call(server, tool, order_id=asked) == (True, call(server, tool, order_id=999)[1])
    assert len(erps.stored) == before


def test_looking_things_up(desk, waiting):
    server = read_server(desk, USERS["jonas"])
    assert call(server, "find_customer", name_or_number="Windhof Metallbau")[1]["number"] == "10014"
    assert call(server, "find_articles", description="hex bolt M8x40 zinc plated")[1][0]["sku"] == "SK-0933-0840-ZN"
    assert call(server, "price_and_stock", customer_number="10014", sku="SK-0933-0840-ZN", pieces=200)[1]["unit_price_eur"] == "0.0990"
    waiting()
    assert "contacts" not in json.dumps(call(server, "find_customer", name_or_number="10014")[1])
    assert len(call(server, "list_orders")[1]) == 1
