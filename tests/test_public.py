"""The public demo: private copies, recorded answers, and rebuilding a copy the server has lost."""

import asyncio
import json

import httpx
import pytest
from fastapi.testclient import TestClient

from orderdesk.public import ACTIONS, NUMBERS, REBUILDS, REQUESTS, Limit, PublicDemo, Recorded, load, make_snapshot, save

PETRA, JONAS = "petra@kranich.example", "jonas@kranich.example"
WANTED = {"clean-pdf": ("written", set()), "wrong-price": ("review", {"price_mismatch"}), "trick": ("review", {"instruction", "price_mismatch"}),
          "no-number": ("review", {"article_unknown"}), "crooked-scan": ("ready", set()), "stranger": ("review", {"sender_unknown"}),
          "french-boxes": ("shadow", set()), "chat-style": ("ready", set()), "own-numbers": ("ready", set())}


@pytest.fixture(scope="module")
def snapshot():
    return make_snapshot(Recorded())


class Browser:
    """Does what app.js does: names its copy, remembers its actions, rebuilds when asked to."""

    def __init__(self, demo, letter, login=PETRA):
        self.http, self.visitor, self.state, self.did, self.rebuilt = TestClient(demo), letter * 32, "", [], 0
        self.sign_in(login)

    def sign_in(self, login):
        self.login = login
        assert self.call("POST", "/api/session", {"login": login}).status_code == 200

    def raw(self, method, path, content=None):
        return self.http.request(method, path, content=content, headers={
            "X-Demo-Visitor": self.visitor, "X-Demo-State": self.state, "Content-Type": "application/json"})

    def again(self, did, method="GET", path="/api/me", body=None):
        return self.raw("POST", "/api/demo/again", json.dumps({"did": did, "method": method, "path": path, "body": body}))

    def call(self, method, path, body=None):
        content = None if body is None else json.dumps(body)
        r = self.raw(method, path, content)
        if r.status_code == 428:
            self.rebuilt += 1
            r = self.again(self.did, method, path, content)
        if r.is_success and r.headers.get("x-demo-state"):
            self.state = r.headers["x-demo-state"]
            self.did.append({"login": self.login, "path": path, "body": content})
        return r

    def get(self, path):
        r = self.call("GET", path)
        assert r.status_code == 200, r.text
        return r.json()

    def send(self, name):
        return self.call("POST", f"/api/samples/{name}", {}).json()["id"]


def test_every_sample_has_a_recorded_answer_and_ends_where_its_text_says(snapshot):
    browser = Browser(PublicDemo(snapshot), "a")
    assert set(NUMBERS) == set(WANTED)
    for name, (status, flags) in WANTED.items():
        order = browser.get(f"/api/orders/{browser.send(name)}")
        assert (order["status"], {f["code"] for f in order["draft"]["flags"] if f["severity"] == "block"}) == (status, flags), name


def test_the_past_shows_one_customer_who_has_earned_it_and_one_open_difference(snapshot):
    card = Browser(PublicDemo(snapshot), "a").get("/api/scorecard")
    by_number = {c["number"]: c for c in card["customers"]}
    assert by_number["30025"]["bar_met"] and by_number["30025"]["mode"] == "auto"
    assert len(by_number["30012"]["to_settle"]) == 1 and not by_number["30012"]["bar_met"]


def test_visitors_never_see_each_other(snapshot):
    demo = PublicDemo(snapshot)
    one, two = Browser(demo, "a"), Browser(demo, "b")
    before = len(two.get("/api/orders"))
    order_id = one.send("clean-pdf")
    one.call("POST", "/api/budget", {"usd": 1})
    assert len(one.get("/api/orders")) == before + 1
    assert len(two.get("/api/orders")) == before and two.get("/api/budget")["cap_usd"] == 5
    assert two.call("GET", f"/api/orders/{order_id}").status_code == 404
    assert len(demo.erps.stored) == len(snapshot.orders)


def test_a_lost_copy_comes_back_exactly(snapshot):
    browser = Browser(PublicDemo(snapshot), "a")
    browser.send("clean-pdf")
    order_id = browser.send("chat-style")
    draft = browser.get(f"/api/orders/{order_id}")["draft"]
    order = {k: draft[k] for k in ("customer_number", "po_number", "delivery_date", "address_code")} | {
        "lines": [{"sku": x["sku"], "quantity": x["quantity"], "unit_price": x["agreed_price"]} for x in draft["lines"]]}
    assert browser.call("POST", f"/api/orders/{order_id}/approve", {"order": order, "answered": []}).status_code == 200
    browser.call("POST", "/api/customers/10027/mode", {"mode": "shadow"})
    log, orders = browser.get("/api/log"), browser.get("/api/orders")
    browser.http = TestClient(PublicDemo(snapshot), cookies=browser.http.cookies)  # another server, which has never heard of this visitor
    assert browser.get("/api/log") == log and browser.get("/api/orders") == orders
    assert browser.rebuilt == 1 and log["broken_at"] is None


def test_the_log_can_be_exported(snapshot):
    lines = Browser(PublicDemo(snapshot), "a").call("GET", "/api/log.jsonl").text.splitlines()
    assert json.loads(lines[-1])["action"] == "log exported"


def test_a_copy_in_another_state_is_rebuilt_not_used(snapshot):
    here, there = PublicDemo(snapshot), PublicDemo(snapshot)
    browser = Browser(here, "a")
    browser.send("clean-pdf")
    cookies = browser.http.cookies
    browser.http = TestClient(there, cookies=cookies)
    browser.send("trick")
    browser.http = TestClient(here, cookies=cookies)  # this server only knows the first of the two orders
    assert sum(o["status"] == "review" for o in browser.get("/api/orders")) == 1
    assert browser.rebuilt == 2


def test_every_request_may_reach_another_server(snapshot):
    servers = [TestClient(PublicDemo(snapshot)) for _ in range(3)]
    browser = Browser(PublicDemo(snapshot), "a")
    cookies = browser.http.cookies
    for i, name in enumerate(["clean-pdf", "trick", "crooked-scan", "no-number"]):
        browser.http = servers[i % 3]
        browser.http.cookies = cookies
        order_id = browser.send(name)
        browser.http = servers[(i + 1) % 3]
        browser.http.cookies = cookies
        assert browser.get(f"/api/orders/{order_id}")["status"] == WANTED[name][0]
    browser.http = servers[0]
    assert len(browser.get("/api/orders")) == len(browser.did) + 41 and browser.get("/api/log")["broken_at"] is None


def test_the_longest_idle_copy_makes_room(snapshot):
    demo = PublicDemo(snapshot, copies=2)
    browsers = [Browser(demo, letter) for letter in "abc"]
    assert len(demo.copies) == 2
    browsers[0].send("trick")
    assert browsers[0].get("/api/orders")[0]["status"] == "review" and len(demo.copies) == 2


def test_a_page_that_asks_for_much_at_once_gets_one_copy(snapshot):
    demo = PublicDemo(snapshot)
    browser = Browser(demo, "a")

    async def load():
        async with httpx.AsyncClient(transport=httpx.ASGITransport(demo), base_url="http://demo", cookies=dict(browser.http.cookies)) as http:
            return await asyncio.gather(*(http.get(p, headers={"X-Demo-Visitor": "b" * 32}) for p in ("/api/me", "/api/orders", "/api/scorecard") * 4))
    assert {r.status_code for r in asyncio.run(load())} == {200}
    assert len(demo.copies) == 2


def test_a_visitor_can_do_nothing_beyond_the_demo(snapshot):
    demo = PublicDemo(snapshot)
    browser = Browser(demo, "a", JONAS)
    upload = browser.http.post("/api/orders", files={"file": ("x.txt", b"hello")},
                               headers={"X-Demo-Visitor": browser.visitor, "X-Demo-State": browser.state})
    assert upload.status_code == 403
    assert browser.raw("POST", "/api/budget", "x" * 70_000).status_code == 413
    assert browser.http.get("/api/orders").status_code == 400  # without a copy of one's own
    for did in ([{"login": PETRA, "path": "/api/orders", "body": "{}"}], [{"login": PETRA, "path": "/api/samples/trick/../../x", "body": "{}"}],
                [{"login": PETRA, "path": "/api/samples/trick", "body": "{}"}] * (ACTIONS + 1), [1], "x"):
        assert browser.again(did).status_code == 422
    # what the interface refuses is refused when it is done again, too
    assert browser.again([{"login": JONAS, "path": "/api/customers/30012/mode", "body": '{"mode": "auto"}'}]).status_code == 410
    for method, path in (("GET", "/"), ("POST", "/api/demo/again"), ("PUT", "/api/orders")):
        assert browser.again([], method, path).status_code == 422


def test_one_visitor_cannot_go_on_for_ever(snapshot):
    demo = PublicDemo(snapshot)
    browser = Browser(demo, "a")
    demo.copies[browser.visitor].actions = ACTIONS
    assert browser.call("POST", "/api/match-shadow", {}).status_code == 429


def test_the_snapshot_survives_being_saved(snapshot, tmp_path):
    save(snapshot, tmp_path)
    again = load(tmp_path)
    assert again.orders == snapshot.orders
    assert Browser(PublicDemo(again), "a").get("/api/log")["broken_at"] is None


def test_the_page_itself_needs_no_copy(snapshot):
    http = TestClient(PublicDemo(snapshot))
    assert http.get("/").status_code == 200 and http.get("/static/app.js").status_code == 200
    assert http.get("/api/demo").json()["public"] is True


def test_one_address_cannot_keep_the_server_busy(snapshot):
    demo, now = PublicDemo(snapshot), [0.0]
    demo.requests, demo.rebuilds = Limit(5, lambda: now[0]), Limit(2, lambda: now[0])
    http = TestClient(demo)

    def ask(address, path="/api/people"):
        headers = {"X-Demo-Visitor": "a" * 32} | ({"X-Vercel-Forwarded-For": address} if address else {})
        if path == "/api/demo/again":
            return http.post(path, headers=headers, json={"did": [], "method": "GET", "path": "/api/people"}).status_code
        return http.get(path, headers=headers).status_code
    assert [ask("1.1.1.1", "/api/demo/again") for _ in range(3)] == [200, 200, 429]
    assert [ask("1.1.1.1") for _ in range(3)] == [200, 200, 429]
    assert ask("2.2.2.2") == 200
    assert {ask(None) for _ in range(8)} == {200}  # no address known: a proxy may stand for everybody
    now[0] = 61
    assert ask("1.1.1.1") == 200
    assert REQUESTS > REBUILDS > 60


def test_what_is_the_same_for_everybody_may_be_cached_and_nothing_else(snapshot):
    http = TestClient(PublicDemo(snapshot))
    for path in ("/", "/send", "/static/app.js", "/static/preview.png", "/api/demo"):
        assert "s-maxage" in http.get(path).headers["cache-control"], path
    assert http.get("/api/people", headers={"X-Demo-Visitor": "b" * 32}).headers["cache-control"] == "no-store"
    assert "s-maxage" not in http.get("/nothing-here").headers.get("cache-control", "")
    assert 'property="og:image"' in http.get("/").text
