"""The web app and its API."""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import os
import secrets
import time
from collections.abc import Callable
from contextlib import asynccontextmanager
from datetime import date
from decimal import Decimal
from pathlib import Path

from fastapi import Depends, FastAPI, File, Form, HTTPException, Request, Response, UploadFile
from fastapi.responses import HTMLResponse, JSONResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from . import scorecard as sc
from .demo import catalog, gallery
from .desk import MODES, Conflict, Desk, NotAllowed, may_see
from .domain import SalesOrder
from .erp.base import ERPDenied, ERPError
from .erp.memory import MemoryErps
from .erp.odoo import OdooErps
from .erp.sap import SapErps, SapSettings
from .gateway import Gateway
from .intake import MAX_BYTES, UnreadableDocument, reopened
from .second_reader import SecondReader
from .store import Store

STATIC = Path(__file__).parent / "web" / "static"
SESSION_SECONDS = 8 * 3600


class Sessions:
    """Signed cookies. The signing key lives as long as the process unless ORDERDESK_SECRET is set."""

    def __init__(self, secret: str | None):
        self.secret = (secret or secrets.token_hex(32)).encode()

    def issue(self, login: str) -> str:
        body = base64.urlsafe_b64encode(json.dumps({"login": login, "until": int(time.time()) + SESSION_SECONDS}).encode()).decode()
        return f"{body}.{self._sign(body)}"

    def read(self, cookie: str) -> str | None:
        body, _, signature = cookie.partition(".")
        if not hmac.compare_digest(signature.encode(), self._sign(body).encode()):
            return None
        data = json.loads(base64.urlsafe_b64decode(body))
        return data["login"] if data["until"] > time.time() else None

    def _sign(self, body: str) -> str:
        return hmac.new(self.secret, body.encode(), hashlib.sha256).hexdigest()


class SignIn(BaseModel):
    login: str


class Approval(BaseModel):
    order: SalesOrder
    answered: list[str] = []


class Reason(BaseModel):
    reason: str = ""


class Settle(BaseModel):
    right: str


class ModeChange(BaseModel):
    mode: str


class Cap(BaseModel):
    usd: float


PREVIEW = """<meta name="description" content="Customers email their orders. This agent enters them in the ERP, and asks a person when something is off.">
<meta property="og:type" content="website">
<meta property="og:title" content="An AI agent that has to earn the right to enter orders">
<meta property="og:description" content="The AI only copies what the email says. Code checks every price and decides. Try it with nine sample orders, no sign-up.">
<meta property="og:image" content="https://order-desk-agent.vercel.app/static/preview.png">
<meta property="og:image:width" content="1200">
<meta property="og:image:height" content="630">
<meta name="twitter:card" content="summary_large_image">"""  # what LinkedIn, X and chats show for a link to the public demo


def desk_from_environment() -> Desk:
    env = os.environ
    store = Store(env.get("ORDERDESK_DB", "sqlite:///orderdesk.db"), float(env.get("ORDERDESK_MONTHLY_CAP_USD", "5")))
    if env.get("ORDERDESK_ERP", "memory") == "odoo":
        keys = json.loads(Path(env.get("ORDERDESK_ERP_KEYS", "erp-keys.json")).read_text())
        erps = OdooErps(env.get("ORDERDESK_ODOO_URL", "http://localhost:8069"), env.get("ORDERDESK_ODOO_DB", "kranich"), keys)
    elif env.get("ORDERDESK_ERP") == "sap":
        erps = SapErps(SapSettings.model_validate_json(Path(env.get("ORDERDESK_SAP", "sap.json")).read_text()))
    else:
        erps = MemoryErps()
    for c in catalog.CUSTOMERS:  # the customer numbers the clerks have collected over the years
        known = store.aliases().get(c["number"], {})
        for code, sku in c["aliases"].items():
            if code not in known:
                store.learn_alias(c["number"], code, sku, "import")
    second = SecondReader() if env.get("ORDERDESK_SECOND_READER") == "1" else None
    return Desk(store, erps, Gateway(env.get("ORDERDESK_MODEL", "anthropic/claude-haiku-5.5"), store), catalog.READER["login"], second_reader=second)


def create_app(desk: Desk | None = None, users: list[dict] | None = None, demo: bool | None = None, public: bool = False,
               secret: str | None = None, sample: Callable[[str], tuple[str, bytes]] | None = None) -> FastAPI:
    """`public` is for strangers, see public.py: no files of their own. `sample` replaces freshly drawn samples."""
    desk = desk or desk_from_environment()
    people = {u["login"]: u for u in users or catalog.CLERKS}
    demo = os.environ.get("ORDERDESK_DEMO", "1") == "1" if demo is None else demo
    sessions = Sessions(secret or os.environ.get("ORDERDESK_SECRET"))

    @asynccontextmanager
    async def lifespan(_: FastAPI):
        desk.resume()
        yield
        if desk.pool:
            desk.pool.shutdown(wait=False, cancel_futures=True)

    app = FastAPI(title="Order desk", lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)
    app.state.desk = desk
    start_page = (STATIC / "index.html").read_text().replace("<!--preview-->", PREVIEW if public else "")

    @app.middleware("http")
    async def headers(request: Request, call_next):
        response = await call_next(request)
        response.headers["Content-Security-Policy"] = ("default-src 'self'; img-src 'self' blob:; style-src 'self'; script-src 'self'; "
                                                       "frame-ancestors 'none'; base-uri 'none'; form-action 'self'")
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["Referrer-Policy"] = "no-referrer"
        if request.url.path.startswith("/api/"):
            response.headers["Cache-Control"] = "no-store"
        if public and response.status_code == 200 and (request.url.path == "/api/demo" or not request.url.path.startswith("/api/")):
            response.headers["Cache-Control"] = "public, max-age=0, s-maxage=3600"  # the same for everybody, so a CDN may answer
        return response

    for kind, status in ((Conflict, 409), (NotAllowed, 403), (ERPDenied, 403), (ERPError, 502), (UnreadableDocument, 422)):
        app.add_exception_handler(kind, lambda _, exc, status=status: JSONResponse({"detail": str(exc)}, status))
    app.add_exception_handler(KeyError, lambda _, exc: JSONResponse({"detail": "There is no such order."}, 404))

    def user(request: Request) -> dict:
        login = sessions.read(request.cookies.get("orderdesk", ""))
        if login not in people:
            raise HTTPException(401, "Sign in first.")
        return people[login]

    def visible(order_id: int, who: dict) -> dict:
        row = desk.store.order(order_id)
        if row is None or not may_see(row, who):
            raise KeyError(order_id)
        return row

    # ---------- signing in ----------

    @app.get("/api/demo")
    def about():
        """What the start page needs to know before anybody has signed in."""
        return {"public": public, "model": desk.gateway.model}

    @app.get("/api/people")
    def list_people():
        return list(people.values()) if demo else []

    @app.post("/api/session")
    def sign_in(body: SignIn, response: Response):
        """Demo only: pick a person, no password. A company login takes this function's place."""
        if not demo or body.login not in people:
            raise HTTPException(403, "This sign-in is only for the demo.")
        response.set_cookie("orderdesk", sessions.issue(body.login), max_age=SESSION_SECONDS, httponly=True, samesite="strict",
                            secure=os.environ.get("ORDERDESK_HTTPS") == "1")
        return people[body.login]

    @app.delete("/api/session")
    def sign_out(response: Response):
        response.delete_cookie("orderdesk")
        return {}

    @app.get("/api/me")
    def me(who: dict = Depends(user)):
        return who | {"demo": demo, "public": public}

    # ---------- orders ----------

    @app.get("/api/orders")
    def list_orders(who: dict = Depends(user)):
        rows = [r for r in desk.store.list_orders() if may_see(r, who)]
        return [{"id": r["id"], "received_at": r["received_at"], "sender": r["sender"], "subject": r["subject"], "status": r["status"],
                 "customer": (r["draft"] or {}).get("customer_name"), "clerk": r["clerk"], "reference": r["reference"], "note": r["note"],
                 "lines": len((r["draft"] or {}).get("lines", [])),
                 "questions": sum(f["severity"] == "block" for f in (r["draft"] or {}).get("flags", [])),
                 "different": sc.unsettled(r["comparison"])} for r in rows]

    @app.get("/api/orders/{order_id}")
    def get_order(order_id: int, who: dict = Depends(user)):
        row = visible(order_id, who)
        name, content = desk.store.file(order_id)
        try:
            incoming = reopened(name, content, row["sender"])
            parts = [{"name": p.name, "text": p.text, "pages": len(p.images)} for p in incoming.parts]
        except UnreadableDocument:
            parts = []
        return {k: row[k] for k in ("id", "received_at", "sender", "subject", "status", "draft", "final", "masked", "reference",
                                    "comparison", "note", "clerk", "cost_usd")} | {
            "file": name, "parts": parts, "steps": desk.store.steps(order_id), "mode": desk.store.mode(row["customer_number"]),
            "log": desk.store.read_log(order_id=order_id)}

    @app.get("/api/orders/{order_id}/page/{part}/{page}")
    def get_page(order_id: int, part: int, page: int, who: dict = Depends(user)):
        row = visible(order_id, who)
        name, content = desk.store.file(order_id)
        images = reopened(name, content, row["sender"]).parts
        if not 0 <= part < len(images) or not 0 <= page < len(images[part].images):
            raise HTTPException(404, "There is no such page.")
        return Response(images[part].images[page], media_type="image/png")

    @app.post("/api/orders", status_code=202)
    def upload(file: UploadFile = File(...), sender: str = Form(""), who: dict = Depends(user)):
        if who["role"] == "auditor":
            raise NotAllowed("Your role does not allow this.")
        if public:
            raise NotAllowed("The public demo takes only its own samples.")
        content = file.file.read(MAX_BYTES + 1)
        order_id, new = desk.receive(file.filename or "upload", content, sender.strip().lower(), by=who["login"])
        return {"id": order_id, "new": new}

    @app.post("/api/orders/{order_id}/approve")
    def approve(order_id: int, body: Approval, who: dict = Depends(user)):
        return {"reference": desk.approve(order_id, who, body.order.model_dump(), body.answered)}

    @app.post("/api/orders/{order_id}/reject")
    def reject(order_id: int, body: Reason, who: dict = Depends(user)):
        desk.reject(order_id, who, body.reason)
        return {}

    @app.post("/api/orders/{order_id}/retry")
    def retry(order_id: int, who: dict = Depends(user)):
        desk.retry(order_id, who)
        return {}

    @app.post("/api/orders/{order_id}/settle")
    def settle(order_id: int, body: Settle, who: dict = Depends(user)):
        desk.settle(order_id, body.right, who)
        return {}

    @app.post("/api/orders/{order_id}/report")
    def report(order_id: int, body: Reason, who: dict = Depends(user)):
        desk.report_error(order_id, who, body.reason)
        return {}

    @app.get("/api/master-data")
    def master_data(who: dict = Depends(user)):
        """What the correction form offers: customers with their addresses, and articles."""
        erp = desk.erps.as_user(desk.reader_login)
        return {"customers": [c.model_dump(include={"number", "name", "addresses", "clerk"}) for c in erp.customers()
                              if who["role"] != "clerk" or c.clerk == who["login"]],
                "articles": [a.model_dump() for a in erp.articles() if a.active]}

    @app.get("/api/price")
    def price(customer: str, sku: str, quantity: Decimal, who: dict = Depends(user)):
        clerk = next((c.clerk for c in desk.erps.as_user(desk.reader_login).customers() if c.number == customer), None)
        if who["role"] == "clerk" and clerk != who["login"]:
            raise NotAllowed("This is another clerk's customer.")
        return {"price": str(desk.erps.as_user(who["login"]).price(customer, sku, quantity))}

    # ---------- scorecard, log, settings ----------

    @app.get("/api/scorecard")
    def get_scorecard(who: dict = Depends(user)):
        modes = desk.store.modes()
        out = []
        for c in desk.erps.as_user(desk.reader_login).customers():
            if who["role"] == "clerk" and c.clerk != who["login"]:
                continue
            rows = [r for r in desk.store.list_orders(customer_number=c.number, limit=10_000) if r["comparison"]]
            last = sorted(rows, key=lambda r: r["id"])[-20:]
            out.append({"number": c.number, "name": c.name, "clerk": c.clerk, "mode": modes.get(c.number, {}).get("mode", "shadow"),
                        "last": [{"id": r["id"], "clean": r["comparison"]["clean"], "same": r["comparison"]["same"],
                                  "right": r["comparison"].get("right")} for r in last]} | desk.scorecard(c.number))
        out.sort(key=lambda c: (-c["compared"], c["name"]))
        return {"customers": out, "all": desk.scorecard() if who["role"] != "clerk" else None, "modes": MODES}

    @app.post("/api/customers/{number}/mode")
    def set_mode(number: str, body: ModeChange, who: dict = Depends(user)):
        desk.set_mode(number, body.mode, who)
        return {}

    @app.post("/api/match-shadow")
    def match_shadow(who: dict = Depends(user)):
        if who["role"] == "auditor":
            raise NotAllowed("Your role does not allow this.")
        return {"compared": desk.match_shadow()}

    def may_read_log(who: dict = Depends(user)) -> dict:
        if who["role"] not in ("manager", "auditor"):
            raise NotAllowed("The decision log is for managers and auditors.")
        return who

    @app.get("/api/log")
    def get_log(_: dict = Depends(may_read_log)):
        return {"entries": desk.store.read_log(limit=300, newest_first=True), "broken_at": desk.store.verify_log()}

    @app.get("/api/log.jsonl")
    def export_log(after: int = 0, who: dict = Depends(may_read_log)):
        """One JSON object per line, the form log collectors such as Splunk or Sentinel read. `after` fetches only what is new."""
        desk.store.write_log(who["login"], "log exported", after=after)

        def lines():
            position = after
            while rows := desk.store.read_log(after=position, limit=500):
                for row in rows:
                    yield json.dumps(row, ensure_ascii=False) + "\n"
                position = rows[-1]["seq"]
        return StreamingResponse(lines(), media_type="application/x-ndjson",
                                 headers={"Content-Disposition": 'attachment; filename="decision-log.jsonl"'})

    @app.get("/api/budget")
    def budget(_: dict = Depends(user)):
        return {"cap_usd": desk.store.cap(), "spent_usd": desk.store.spent(), "model": desk.gateway.model}

    @app.post("/api/budget")
    def set_budget(body: Cap, who: dict = Depends(user)):
        desk.set_cap(body.usd, who)
        return {}

    # ---------- demo ----------

    @app.get("/api/samples")
    def samples(_: dict = Depends(user)):
        return gallery.SAMPLES if demo else []

    @app.post("/api/samples/{name}", status_code=202)
    def send_sample(name: str, who: dict = Depends(user)):
        if not demo or name not in {s["name"] for s in gallery.SAMPLES}:
            raise HTTPException(404, "There is no such sample.")
        if who["role"] == "auditor":
            raise NotAllowed("Your role does not allow this.")
        file, content = sample(name) if sample else gallery.build(name, date.today())
        order_id, new = desk.receive(file, content, by=who["login"])
        return {"id": order_id, "new": new}

    app.mount("/static", StaticFiles(directory=STATIC), name="static")

    @app.get("/")
    @app.get("/{page}")
    @app.get("/orders/{order_id}")
    def index(page: str = "", order_id: int = 0):
        if page not in ("", "scorecard", "log", "send"):
            raise HTTPException(404)
        return HTMLResponse(start_page)

    return app
