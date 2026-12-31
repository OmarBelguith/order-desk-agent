"""The public demo: strangers try the desk, each in a private copy, and nobody pays for a model.

    python -m orderdesk.public                     serve it on $PORT (default 80)
    python -m orderdesk.public build DIR           prepare the past orders, so a server starts at once
    python -m orderdesk.public record --max-usd X  ask the model again for answers that are not recorded yet

Every visitor gets an own desk, database and ERP in memory, started from the same snapshot. Nothing is shared between
visitors, so nothing one of them types can reach another. The model's answers for the samples are recorded; everything
after the model runs live.

A free host may stop the server or start a second one at any moment, and the copies are gone or elsewhere then. So the
browser keeps the list of what its visitor did. When the server does not know a visitor in the state the browser
expects, it says so (428), and the browser sends the request again together with the list. The server first does
everything on the list again on a fresh copy. One request carries it all, because the next may reach another server. Clock, samples and
answers are fixed, so the result is the same to the last hash in the log.
"""

from __future__ import annotations

import argparse
import asyncio
import hashlib
import json
import os
import re
import tempfile
import threading
import time
from collections import OrderedDict
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import NamedTuple

import httpx
from starlette.concurrency import run_in_threadpool
from starlette.responses import JSONResponse

from .app import Sessions, create_app
from .demo import catalog, gallery
from .demo.history import past_orders
from .desk import Desk
from .domain import StoredOrder
from .erp.memory import MemoryErps
from .gateway import Gateway, ModelUnavailable, Reply, fingerprint
from .store import Store

MODEL = "anthropic/claude-haiku-5.5"
ANSWERS = Path(__file__).parent / "demo" / "answers.jsonl"
TODAY = date(2027, 1, 4)  # a Monday; the samples ask for delivery later that month
OPENS = datetime(2027, 1, 4, 15, tzinfo=UTC)
NUMBERS = {s["name"]: 4100 + 37 * i for i, s in enumerate(gallery.SAMPLES)}  # a fixed order number for each sample
PLAN = {"30025": 22, "30012": 14, "20011": 5}  # customer number -> past orders
CLERK_MISTAKE = ("30012", 9)
MODES = {"30025": "auto", "30012": "approve", "10014": "approve", "10033": "approve", "10027": "approve"}  # everyone else is still in shadow mode
COPIES = 100  # visitors kept at once; the longest idle one goes first and comes back through its list
ACTIONS = 80  # what one visitor can do before starting over
BODY = 64 * 1024
REQUESTS, REBUILDS = 600, 120  # for one address in a minute; a click needs about five, and any of them may be a rebuild
SECRET = "nothing to protect: everybody may pick everybody in the demo"
AGAIN = "/api/demo/again"
VISITOR = re.compile(r"[0-9a-f]{32}")
REPLAYABLE = re.compile(r"/api/(samples/[a-z-]+|orders/\d+/(approve|reject|retry|settle|report)|customers/\d+/mode|match-shadow|budget)")


class Recorded:
    """Stands in for the gateway and answers from the recording, with the cost and time the real call had."""

    def __init__(self, live: Gateway | None = None):
        self.model, self.live, self.used, self.lock = MODEL, live, {}, threading.Lock()
        self.known = {r["key"]: r for r in map(json.loads, ANSWERS.read_text().splitlines())} if ANSWERS.exists() else {}

    def for_store(self, store: Store) -> _Metered:
        return _Metered(self, store)

    def answer(self, messages, schema_name, schema) -> dict:
        key = fingerprint(self.model, messages, schema)
        record = self.known.get(key)
        if record is None:
            if self.live is None:
                raise ModelUnavailable("The public demo only knows its own samples.")
            r = self.live.complete(messages, schema_name, schema)
            record = {"key": key, "text": r.text, "cost_usd": r.cost_usd, "ms": r.ms}
        with self.lock:
            self.known[key] = self.used[key] = record
        return record


class _Metered:
    def __init__(self, recorded: Recorded, store: Store):
        self.recorded, self.store, self.model = recorded, store, recorded.model

    def complete(self, messages, schema_name, schema, model=None) -> Reply:
        record = self.recorded.answer(messages, schema_name, schema)
        self.store.settle(self.store.reserve(record["cost_usd"]), record["cost_usd"])
        return Reply(record["text"], self.model, record["cost_usd"], record["ms"])


class Snapshot(NamedTuple):
    database: bytes
    orders: list[StoredOrder]


class Clock:
    """Stands still, except for one second with every look, so that doing the same again gives the same times."""

    def __init__(self, at: datetime):
        self.at = at

    def __call__(self) -> datetime:
        self.at += timedelta(seconds=1)
        return self.at


def make_snapshot(recorded: Recorded) -> Snapshot:
    """Let the past orders go through the real desk, each on its own day."""
    clock = Clock(OPENS)
    store, erps = Store("sqlite://", clock=clock), MemoryErps(TODAY, "en")
    for c in catalog.CUSTOMERS:
        for code, sku in c["aliases"].items():
            store.learn_alias(c["number"], code, sku, "import")
    desk = Desk(store, erps, recorded.for_store(store), catalog.READER["login"], workers=0, today=lambda: clock.at.date())

    def day_of(n: int, of: int) -> date:
        day = TODAY - timedelta(days=4 + (of - 1 - n) * 40 // of)
        return day - timedelta(days=max(0, day.weekday() - 4))

    for n, past in enumerate(sorted(past_orders(PLAN, CLERK_MISTAKE, day_of, scans=False), key=lambda p: p.day)):
        clock.at = datetime(past.day.year, past.day.month, past.day.day, 8 + n % 7, n * 7 % 60, tzinfo=UTC)
        erps.today = past.day
        desk.receive("order.eml", past.mail, by="inbox")
        clock.at += timedelta(minutes=20)
        erps.as_user(past.clerk).create_order(past.order, origin="")
        desk.match_shadow()
    clock.at = OPENS - timedelta(hours=1)
    manager = next(u for u in catalog.CLERKS if u["role"] == "manager")
    for number, mode in MODES.items():
        desk.set_mode(number, mode, manager)
    return Snapshot(store.dump(), erps.stored)


def save(snapshot: Snapshot, folder: Path) -> None:
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "history.sqlite").write_bytes(snapshot.database)
    (folder / "erp.json").write_text(json.dumps([o.model_dump(mode="json") for o in snapshot.orders]))


def load(folder: Path) -> Snapshot:
    return Snapshot((folder / "history.sqlite").read_bytes(),
                    [StoredOrder.model_validate(o) for o in json.loads((folder / "erp.json").read_text())])


class Copy:
    """One visitor's own order desk."""

    def __init__(self, demo: PublicDemo):
        self.clock = Clock(OPENS)
        self.store = Store(clock=self.clock, snapshot=demo.snapshot.database)
        self.desk = Desk(self.store, demo.erps.copy(), demo.recorded.for_store(self.store), catalog.READER["login"], workers=0, today=lambda: TODAY)
        self.app = create_app(self.desk, demo=True, public=True, secret=SECRET, sample=demo.sample)
        self.lock = asyncio.Lock()
        self.state, self.actions, self.users, self.gone = "", 0, 0, False

    def did(self, path: str, body: bytes) -> None:
        """Note one successful action. `state` names everything done so far, in order."""
        self.state = hashlib.sha256(f"{self.state} {path} ".encode() + body).hexdigest()[:16]
        self.actions += 1

    def tick(self) -> None:
        self.clock.at = OPENS + timedelta(minutes=2 * self.actions)

    def close_if_done(self) -> None:
        if self.gone and not self.users:
            self.store.engine.dispose()


class Limit:
    """How often each address came in this minute. One server only counts for itself; a budget at the host is the real end."""

    def __init__(self, most: int, now=time.monotonic):
        self.most, self.now, self.minute, self.seen = most, now, 0, {}

    def reached(self, address: str) -> bool:
        if (minute := int(self.now() // 60)) != self.minute:
            self.minute, self.seen = minute, {}
        self.seen[address] = self.seen.get(address, 0) + 1
        return self.seen[address] > self.most


class PublicDemo:
    """The ASGI app. It finds the visitor's copy and hands the request to it."""

    def __init__(self, snapshot: Snapshot | None = None, copies: int = COPIES):
        self.recorded = Recorded()
        folder = os.environ.get("ORDERDESK_PUBLIC_DIR")
        self.snapshot = snapshot or (load(Path(folder)) if folder else make_snapshot(self.recorded))
        self.erps = MemoryErps(TODAY, "en")
        self.erps.stored = list(self.snapshot.orders)
        self.samples = {name: gallery.build(name, TODAY, number) for name, number in NUMBERS.items()}
        self.copies: OrderedDict[str, Copy] = OrderedDict()
        self.most, self.replays = copies, asyncio.Semaphore(2)
        self.requests, self.rebuilds = Limit(REQUESTS), Limit(REBUILDS)
        self.shell = Copy(self).app  # serves the page and its files, which are the same for everybody

    def sample(self, name: str) -> tuple[str, bytes]:
        return self.samples[name]

    async def __call__(self, scope, receive, send) -> None:
        if scope["type"] == "lifespan":
            while (await receive())["type"] != "lifespan.shutdown":
                await send({"type": "lifespan.startup.complete"})
            return await send({"type": "lifespan.shutdown.complete"})
        if scope["type"] != "http":
            return
        path = scope["path"]
        if not path.startswith("/api/") or path == "/api/demo":
            return await self.shell(scope, receive, send)
        headers = dict(scope["headers"])
        visitor, state = (headers.get(f"x-demo-{k}".encode(), b"").decode("latin-1") for k in ("visitor", "state"))
        # Vercel sets this header itself. On another host the nearest address may be a proxy that everybody shares, so nothing is counted
        address = headers.get(b"x-vercel-forwarded-for", b"").decode("latin-1")
        if address and (self.requests.reached(address) or (path == AGAIN and self.rebuilds.reached(address))):
            return await _say(429, "That was a lot at once. Wait a minute, then go on.")(scope, receive, send)
        if not VISITOR.fullmatch(visitor):
            return await _say(400, "Open the demo's start page first.")(scope, receive, send)
        body = await _body(receive, BODY * 4 if path == AGAIN else BODY)
        if body is None:
            return await _say(413, "That is too long for the demo.")(scope, receive, send)
        if path == AGAIN:
            try:
                did, method, target, body = _unpack(body)
            except (ValueError, KeyError, TypeError):
                return await _say(422, "This is not a list of actions.")(scope, receive, send)
            copy = await self.rebuild(did)
            if copy is None:
                return await _say(410, "This copy is from an older version of the demo.")(scope, receive, send)
            self.keep(visitor, copy)
            state, (path, _, query) = copy.state, target.partition("?")
            scope = scope | {"method": method, "path": path, "raw_path": path.encode(), "query_string": query.encode()}
        else:
            copy = self.copies.get(visitor)
            if copy is None and not state:
                copy = await run_in_threadpool(Copy, self)
                copy = self.copies.get(visitor) or self.keep(visitor, copy)  # a page asks for several things at once
            if copy is None:
                return await _say(428, "The server has to rebuild your copy first.")(scope, receive, send)
        copy.users += 1
        try:
            async with copy.lock:
                await self.run(copy, state, scope, body, receive, send)
        finally:
            copy.users -= 1
            copy.close_if_done()

    async def run(self, copy: Copy, state: str, scope, body: bytes, receive, send) -> None:
        if copy.state != state:
            return await _say(428, "The server has to rebuild your copy first.")(scope, receive, send)
        path = scope["path"]
        acts = scope["method"] == "POST" and path != "/api/session"
        if acts and copy.actions >= ACTIONS:
            return await _say(429, "You have tried a lot in this copy. Choose “Start over” for a fresh one.")(scope, receive, send)
        copy.tick()
        given = False

        async def replay_body():
            nonlocal given
            if given:
                return await receive()  # from here on only the news that the visitor has gone
            given = True
            return {"type": "http.request", "body": body, "more_body": False}

        async def note(message):
            if message["type"] == "http.response.start" and acts:
                if message["status"] < 400:
                    copy.did(path, body)
                message["headers"] = [*message["headers"], (b"x-demo-state", copy.state.encode())]
            await send(message)
        await copy.app(scope, replay_body, note)

    def keep(self, visitor: str, copy: Copy) -> Copy:
        gone = [self.copies.pop(visitor, None)]
        self.copies[visitor] = copy
        while len(self.copies) > self.most:
            gone.append(self.copies.popitem(last=False)[1])
        for old in filter(None, gone):
            old.gone = True
            old.close_if_done()
        return copy

    async def rebuild(self, did: list[tuple[str, str, bytes]]) -> Copy | None:
        """Do again what a visitor did before. Runs through the same endpoints, so it can do nothing a visitor cannot."""
        async with self.replays:
            copy = await run_in_threadpool(Copy, self)
            async with httpx.AsyncClient(transport=httpx.ASGITransport(copy.app), base_url="http://demo") as client:
                for login, path, content in did:
                    copy.tick()
                    r = await client.post(path, content=content, headers={"content-type": "application/json",
                                                                          "cookie": f"orderdesk={Sessions(SECRET).issue(login)}"})
                    if r.status_code >= 400:
                        copy.gone = True
                        copy.close_if_done()
                        return None
                    copy.did(path, content)
        return copy


def _unpack(body: bytes) -> tuple[list[tuple[str, str, bytes]], str, str, bytes]:
    """What the visitor did so far, and the request that found no copy."""
    data = json.loads(body)
    did = [(str(a["login"]), str(a["path"]), str(a["body"]).encode()) for a in data["did"]]
    method, path = data["method"], str(data["path"])
    if len(did) > ACTIONS or not all(REPLAYABLE.fullmatch(p) for _, p, _ in did):
        raise ValueError
    if method not in ("GET", "POST", "DELETE") or not path.startswith("/api/") or path.startswith("/api/demo"):
        raise ValueError
    return did, method, path, (data.get("body") or "").encode()


def _say(status: int, text: str) -> JSONResponse:
    return JSONResponse({"detail": text}, status, headers={"Cache-Control": "no-store"})


async def _body(receive, most: int) -> bytes | None:
    out = b""
    while True:
        message = await receive()
        out += message.get("body", b"")
        if len(out) > most:
            return None
        if not message.get("more_body"):
            return out


def record(max_usd: float) -> None:
    """Ask the model for what is missing, and drop answers nothing uses any more."""
    spending = Store("sqlite://", max_usd)
    recorded = Recorded(Gateway(MODEL, spending))
    snapshot = make_snapshot(recorded)
    demo = PublicDemo(snapshot)
    demo.recorded = recorded
    for name in NUMBERS:
        copy = Copy(demo)
        order_id, _ = copy.desk.receive(*demo.sample(name))
        row = copy.store.order(order_id)
        flags = [f["code"] for f in (row["draft"] or {}).get("flags", []) if f["severity"] == "block"]
        print(f"{name:14}{row['status']:10}{', '.join(flags)}{row['note'] or ''}")
    ANSWERS.write_text("".join(json.dumps(recorded.used[k], ensure_ascii=False) + "\n" for k in sorted(recorded.used)))
    print(f"{len(recorded.used)} answers, ${spending.spent():.4f} spent now")


def main() -> None:
    parser = argparse.ArgumentParser(description="The public demo")
    parser.add_argument("what", nargs="?", choices=["serve", "build", "record"], default="serve")
    parser.add_argument("folder", nargs="?", type=Path)
    parser.add_argument("--max-usd", type=float, default=0.0)
    args = parser.parse_args()
    if args.what == "record":
        return record(args.max_usd)
    if args.what == "build":
        started = time.monotonic()
        save(make_snapshot(Recorded()), args.folder or Path(tempfile.gettempdir()) / "orderdesk-public")
        return print(f"built in {time.monotonic() - started:.1f} s")
    import uvicorn
    uvicorn.run(PublicDemo(), host="0.0.0.0", port=int(os.environ.get("PORT", "80")), proxy_headers=False, access_log=False)


if __name__ == "__main__":
    main()
