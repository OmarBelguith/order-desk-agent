import json

import pytest
from fastapi.testclient import TestClient

from orderdesk.app import create_app

from .conftest import USERS, letter, reading


@pytest.fixture
def client(desk):
    def signed_in(name=None):
        c = TestClient(create_app(desk, demo=True))
        if name:
            assert c.post("/api/session", json={"login": USERS[name]["login"]}).status_code == 200
        return c
    return signed_in


def test_nothing_without_signing_in(client):
    c = client()
    for path in ("me", "orders", "orders/1", "scorecard", "log", "log.jsonl", "budget", "master-data", "orders/1/page/0/0"):
        assert c.get("/api/" + path).status_code == 401, path
    for path in ("orders/1/approve", "orders/1/reject", "customers/10014/mode", "budget", "samples/trick", "match-shadow"):
        assert c.post("/api/" + path, json={"order": {"customer_number": "x"}, "mode": "auto", "usd": 1}).status_code == 401, path


def test_a_forged_cookie_is_refused(client):
    c = client("jonas")
    body, _, signature = c.cookies["orderdesk"].partition(".")
    c.cookies.clear()
    c.cookies.set("orderdesk", client("petra").cookies["orderdesk"].partition(".")[0] + "." + signature)
    assert c.get("/api/me").status_code == 401
    c.cookies.set("orderdesk", "a.b.c")
    assert c.get("/api/me").status_code == 401


def test_no_demo_sign_in_outside_the_demo(desk):
    c = TestClient(create_app(desk, demo=False))
    assert c.post("/api/session", json={"login": USERS["petra"]["login"]}).status_code == 403 and c.get("/api/people").json() == []


def test_a_clerk_sees_only_their_customers(client, send):
    order_id = send()
    assert [o["id"] for o in client("jonas").get("/api/orders").json()] == [order_id]
    mara = client("mara")
    assert mara.get("/api/orders").json() == [] and mara.get(f"/api/orders/{order_id}").status_code == 404
    assert mara.get(f"/api/orders/{order_id}/page/0/0").status_code == 404
    assert {c["clerk"] for c in mara.get("/api/scorecard").json()["customers"]} == {USERS["mara"]["login"]}


def test_a_clerk_sees_only_their_customers_prices(client):
    path = "/api/price?customer=10014&sku=SK-0933-0840-ZN&quantity=100"
    assert [client(who).get(path).status_code for who in ("jonas", "mara", "petra")] == [200, 403, 200]


def test_the_log_is_for_managers_and_auditors(client, send):
    send()
    assert client("jonas").get("/api/log").status_code == client("jonas").get("/api/log.jsonl").status_code == 403
    exported = client("yannick").get("/api/log.jsonl").text.splitlines()
    assert [json.loads(x)["action"] for x in exported][:2] == ["received", "model call"]


def test_the_auditor_changes_nothing(client, send):
    order_id = send()
    c = client("yannick")
    for path, body in ((f"orders/{order_id}/reject", {}), ("customers/10014/mode", {"mode": "approve"}), ("budget", {"usd": 1}),
                       ("samples/trick", {}), ("match-shadow", {})):
        assert c.post("/api/" + path, json=body).status_code == 403, path


def test_uploading_and_reading_an_order(client, desk, gateway):
    gateway.next = reading()
    c = client("jonas")
    r = c.post("/api/orders", files={"file": ("a.eml", letter(gateway.next))})
    desk.pool.shutdown(wait=True)
    data = c.get(f"/api/orders/{r.json()['id']}").json()
    assert data["status"] == "shadow" and [s["state"] for s in data["steps"]] == ["done"] * 5
    assert c.post("/api/orders", files={"file": ("a.exe", b"MZ")}).status_code == 422
    assert c.post("/api/orders", files={"file": ("a.pdf", b"not a pdf")}).status_code == 422


def test_pages_and_headers(client):
    c = client()
    r = c.get("/orders/3")
    assert r.status_code == 200 and "script-src 'self'" in r.headers["content-security-policy"]
    assert c.get("/nothing").status_code == 404
