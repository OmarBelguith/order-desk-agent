"""The order desk: takes an order from the inbox to the ERP, one recorded step at a time.

Statuses
    received, working        the agent is on it
    review                   a person has to decide; the flags say why
    ready                    nothing is wrong, waiting for a clerk's click
    shadow                   recorded only; the clerk enters the order in the ERP as before
    compared                 shadow order that has been held against the clerk's
    writing, written         on its way into the ERP, and in it with every field read back
    not_order, rejected      closed without an ERP order
    failed                   could not be read; the reason is in `note`
"""

from __future__ import annotations

import math
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime
from typing import Any

from rapidfuzz import fuzz

from . import scorecard as sc
from .checks import build_draft, terms_key
from .domain import Draft, OrderLine, ReadOrder, SalesOrder, Severity, StoredOrder
from .erp.base import ERPDenied, ERPError, Erps, ERPUnavailable, ERPUnreachable
from .gateway import CapReached, Gateway, ModelUnavailable
from .intake import UnreadableDocument, reopened
from .masking import Masker
from .matching import key
from .reader import PROMPT_VERSION, ReadFailed, read_order
from .store import Store

AGENT = "order desk agent"
MODES = ("shadow", "approve", "auto")
SPOT_CHECK_EVERY = 10  # in auto mode, every tenth clean order still goes to a person
OPEN = {"review", "ready"}
WAITING = {"review", "ready", "shadow", "writing", "working"}


class NotAllowed(PermissionError):
    pass


class Conflict(RuntimeError):
    """The order is not in a state that allows this."""


class Desk:
    def __init__(self, store: Store, erps: Erps, gateway: Gateway, reader_login: str, workers: int = 2, today=date.today,
                 second_reader=None):
        self.store, self.erps, self.gateway = store, erps, gateway
        self.reader_login = reader_login  # opens the master data before the responsible clerk is known
        self.pool = ThreadPoolExecutor(workers, thread_name_prefix="desk") if workers else None  # without workers, the caller waits
        self.today = today
        self.second_reader = second_reader  # reads scans a second time; see second_reader.py

    def origin(self, order_id: int) -> str:
        """The mark an order carries in the ERP. It makes a second attempt find the first one."""
        return f"orderdesk:{self.store.instance}:{order_id}"

    # ---------- receiving ----------

    def receive(self, name: str, content: bytes, sender: str = "", by: str = "inbox", wait: bool = False) -> tuple[int, bool]:
        incoming = reopened(name, content, sender)
        order_id, new = self.store.add_order(name, content, incoming.sender, incoming.subject, incoming.message_id)
        if new:
            self.store.write_log(by, "received", order_id, file=name, sender=incoming.sender)
            self._start(order_id, wait)
        return order_id, new

    def _start(self, order_id: int, wait: bool) -> None:
        if wait or self.pool is None:
            self.process(order_id)
        else:
            self.pool.submit(self.process, order_id)

    def resume(self) -> None:
        """After a restart: pick up what was interrupted. Reading twice is harmless, and writing checks first."""
        for order in self.store.list_orders({"received", "working"}):
            self.store.update(order["id"], status="received")
            self._start(order["id"], False)
        for order in self.store.list_orders({"writing"}):
            self.store.write_log(AGENT, "write interrupted", order["id"], unanswered=True)
            self.store.update(order["id"], status="review", note="Interrupted while writing. Approve again: an order that already "
                              "reached the ERP is found and not entered twice.")

    def retry(self, order_id: int, user: dict) -> None:
        self._must(user, "clerk", "manager")
        self._visible(order_id, user)
        if not self.store.claim(order_id, {"failed"}, "received"):
            raise Conflict("Only an order that failed can be read again.")
        self.store.write_log(user["login"], "read again", order_id)
        self._start(order_id, False)

    # ---------- the six steps ----------

    def process(self, order_id: int) -> None:
        if not self.store.claim(order_id, {"received"}, "working"):
            return
        try:
            self._process(order_id)
        except (UnreadableDocument, ReadFailed, ModelUnavailable, CapReached, ERPError) as exc:
            self._fail(order_id, str(exc))
        except Exception as exc:
            self._fail(order_id, "Something went wrong inside the order desk. The decision log has the details.",
                       error=f"{type(exc).__name__}: {exc}")

    def _fail(self, order_id: int, note: str, **detail) -> None:
        for step in self.store.steps(order_id):
            if step["state"] == "running":
                self.store.step(order_id, step["name"], "failed", note)
        self.store.update(order_id, status="failed", note=note)
        self.store.write_log(AGENT, "failed", order_id, reason=note, **detail)

    def _process(self, order_id: int) -> None:
        row = self.store.order(order_id)
        name, content = self.store.file(order_id)
        reader = self.erps.as_user(self.reader_login)

        with self._step(order_id, "arrive") as say:
            incoming = reopened(name, content, row["sender"])
            say(", ".join(f"{p.name} ({'image' if p.images else 'text'})" for p in incoming.parts) or "nothing inside")

        with self._step(order_id, "read") as say:
            customers = reader.customers()
            masker = Masker([n for c in customers for n in c.contacts])
            result = read_order(incoming, self.gateway, masker)
            read = result.order
            self.store.update(order_id, read=read.model_dump(mode="json"), masked=result.masked,
                              cost_usd=row["cost_usd"] + result.cost_usd)
            self.store.write_log(AGENT, "model call", order_id, model=result.model, prompt=PROMPT_VERSION, cost_usd=result.cost_usd,
                                 ms=result.ms, masked=sorted(result.masked), images_sent_unmasked=result.images_sent)
            say(f"{_count(len(read.lines), 'line')}, {_count(len(result.masked), 'personal detail')} masked"
                + (f", {_count(result.images_sent, 'image')} sent unmasked" if result.images_sent else ""), result.ms)  # a recorded answer keeps the time of the real call

        with self._step(order_id, "match") as say:
            waiting = self._waiting(order_id)
            second = self._read_again(order_id, incoming)
            draft = build_draft(read, incoming, reader, self.store.aliases(), self.today(), waiting, self.origin(order_id), second)
            clerk = next((c.clerk for c in customers if c.number == draft.customer_number), None)
            self.store.update(order_id, customer_number=draft.customer_number, clerk=clerk, draft=draft.model_dump(mode="json"))
            found = sum(line.sku is not None for line in draft.lines)
            say(f"{draft.customer_name or 'customer unknown'}, {found} of {len(draft.lines)} articles")

        with self._step(order_id, "check") as say:
            blocks = [f for f in draft.flags if f.severity is Severity.BLOCK]
            self.store.write_log(AGENT, "checked", order_id, customer=draft.customer_number, clean=draft.clean,
                                 flags=[f.model_dump(mode="json") for f in draft.flags])
            say("nothing to ask" if not blocks else f"{_count(len(blocks), 'question')} for a person")

        with self._step(order_id, "decide") as say:
            status, why = self._decide(order_id, read, draft)
            self.store.write_log(AGENT, "decided", order_id, status=status, reason=why)
            if status != "writing":
                self.store.update(order_id, status=status, note=None)
            say(why)
        if status == "writing":
            self.store.update(order_id, status="writing", note=None)
            self._write(order_id, draft.to_sales_order(), clerk, AGENT)

    def _read_again(self, order_id: int, incoming) -> list | None:
        """The second reader can only take a question away, so when it fails, the question simply stays."""
        if self.second_reader is None or not incoming.has_images:
            return None
        try:
            return self.second_reader(incoming)
        except Exception as exc:
            self.store.write_log(AGENT, "second reader failed", order_id, error=f"{type(exc).__name__}: {exc}")
            return None

    def _decide(self, order_id: int, read: ReadOrder, draft: Draft) -> tuple[str, str]:
        if read.kind in {"quote_request", "other"}:
            return "not_order", "Not an order. Nothing to enter."
        mode = self.store.mode(draft.customer_number)
        if draft.customer_number is None:
            return "review", "The customer has to be settled by a person."
        if mode == "shadow":
            return "shadow", "Shadow mode: recorded, not entered. Waiting for the clerk's own entry."
        if not draft.clean:
            return "review", "A person has to answer the open questions."
        if mode == "approve":
            return "ready", "Nothing to ask. One click enters it."
        if order_id % SPOT_CHECK_EVERY == 0:
            return "ready", "Spot check: every tenth order goes to a person although nothing is wrong."
        return "writing", "Nothing to ask, and this customer's orders have earned it."

    def _waiting(self, order_id: int) -> list[StoredOrder]:
        """Orders in the desk that the ERP cannot know about yet, for the duplicate check."""
        out = []
        for row in self.store.list_orders(WAITING):
            if row["id"] == order_id or not row["draft"] or not row["customer_number"]:
                continue
            draft = Draft.model_validate(row["draft"])
            out.append(StoredOrder(
                reference=f"order {row['id']} in the order desk", customer_number=row["customer_number"], po_number=draft.po_number,
                created_on=datetime.fromisoformat(row["received_at"]).date(),
                lines=[OrderLine(sku=x.sku, quantity=x.quantity, unit_price=x.agreed_price or 0)
                       for x in draft.lines if x.sku and x.quantity is not None]))
        return out

    # ---------- writing ----------

    def _write(self, order_id: int, order: SalesOrder, login: str | None, actor: str) -> str | None:
        """Enter one order with one person's rights, then read it back. `status` must be "writing" already."""
        self.store.update(order_id, final=order.model_dump(mode="json"))
        started = time.monotonic()
        self.store.step(order_id, "write", "running")
        unanswered = False

        def stop(note: str) -> None:  # the log comes first: once the status changes, the next person can approve
            self.store.write_log(actor, "write failed", order_id, acting_for=login, reason=note, **({"unanswered": True} if unanswered else {}))
            self.store.step(order_id, "write", "failed", note, _ms(started))
            self.store.update(order_id, status="review", note=note)

        try:
            if login is None:
                raise ERPDenied("No clerk is responsible for this customer, so there are no rights to act with.")
            erp = self.erps.as_user(login)
            stored = erp.find_by_origin(self.origin(order_id))  # an earlier attempt may have got through
            if stored is None:
                if wait := self._settling(order_id, erp.settle_seconds):
                    raise ERPUnavailable(f"The last attempt got no answer, so the order may still arrive in the ERP. Don't enter it by hand. "
                                         f"Approve again in {wait} min.")
                try:
                    erp.create_order(order, self.origin(order_id))
                except ERPUnreachable:
                    raise
                except ERPUnavailable:
                    unanswered = True  # the order may be in, on its way or lost; the next line finds out only the first
                stored = erp.find_by_origin(self.origin(order_id))
            if stored is None:
                raise ERPUnavailable("The ERP did not confirm the order.")
        except ERPError as exc:
            stop("The ERP did not confirm the order. It may still arrive, so don't enter it by hand. Approve again in a few minutes: "
                 "if it has arrived, it is found and not entered twice." if unanswered else str(exc))
            return None
        check = sc.compare(order, stored)
        if not check["same"]:
            wrong = ", ".join(sorted({f["field"] for f in check["fields"] if not f["same"]}))
            stop(f"{stored.reference} is in the ERP but differs from what was sent ({wrong}). Correct it there.")
            self.store.update(order_id, reference=stored.reference)
            return None
        self.store.step(order_id, "write", "done", f"{stored.reference}, read back and identical", _ms(started))
        self.store.update(order_id, status="written", reference=stored.reference, note=None)
        self.store.write_log(actor, "written", order_id, acting_for=login, reference=stored.reference,
                             order=order.model_dump(mode="json"))
        return stored.reference

    def _settling(self, order_id: int, seconds: int) -> int:
        """Minutes until a write that got no answer can no longer go through. Read from the log, so a restart or a second process knows it too."""
        last = next((e["at"] for e in self.store.read_log(order_id=order_id, newest_first=True) if e["detail"].get("unanswered")), None)
        if last is None:
            return 0
        passed = (datetime.fromisoformat(self.store.now()) - datetime.fromisoformat(last)).total_seconds()
        return max(0, math.ceil((seconds - passed) / 60))

    # ---------- what people do ----------

    def approve(self, order_id: int, user: dict, corrected: dict[str, Any], answered: list[str]) -> str:
        """Enter an order as the person who approves it.

        `corrected` is the order as the person wants it. `answered` lists the codes
        of the blocking flags the person has seen; one they have not seen stops it.
        """
        self._must(user, "clerk", "manager")
        row = self._visible(order_id, user)
        if row["reference"]:
            raise Conflict(f"This order is already in the ERP as {row['reference']}.")
        order = SalesOrder.model_validate(corrected)
        self._sane(order, user)
        draft = Draft.model_validate(row["draft"])
        open_flags = {f.code for f in draft.flags if f.severity is Severity.BLOCK}
        erp = self.erps.as_user(user["login"])
        for other in erp.orders(order.customer_number) + self._waiting(order_id):  # may have arrived since the check
            if (other.customer_number == order.customer_number and order.po_number and other.po_number
                    and other.origin != self.origin(order_id) and key(other.po_number) == key(order.po_number)):
                open_flags.add("duplicate")
        if unseen := open_flags - set(answered):
            raise Conflict("Still open: " + ", ".join(sorted(unseen)).replace("_", " ") + ".")
        if not self.store.claim(order_id, OPEN, "writing"):
            raise Conflict("Someone else has already dealt with this order.")
        try:
            self.store.write_log(user["login"], "approved", order_id, answered=sorted(open_flags))
            reference = self._write(order_id, order, user["login"], user["login"])
        except Exception:
            self.store.claim(order_id, {"writing"}, "review")
            raise
        if reference is None:
            raise Conflict(self.store.order(order_id)["note"])
        self._learn(order_id, draft, order, user)
        self._record_comparison(order_id, draft, order, user["login"])
        return reference

    def _sane(self, order: SalesOrder, user: dict) -> None:
        erp = self.erps.as_user(user["login"])
        customer = next((c for c in erp.customers() if c.number == order.customer_number), None)
        if customer is None:
            raise Conflict("Choose a customer.")
        if order.address_code not in {a.code for a in customer.addresses}:
            raise Conflict("Choose a delivery address of this customer.")
        active = {a.sku for a in erp.articles() if a.active}
        if not order.lines:
            raise Conflict("The order has no lines.")
        for i, line in enumerate(order.lines, 1):
            if line.sku not in active:
                raise Conflict(f"Line {i}: choose an article.")
            if line.quantity <= 0 or line.unit_price < 0:
                raise Conflict(f"Line {i}: the quantity or price is not possible.")

    def _learn(self, order_id: int, draft: Draft, order: SalesOrder, user: dict) -> None:
        """What a clerk has just settled is known from now on: a customer's article number, or the payment terms on every order of theirs."""
        for flag in draft.flags:
            if flag.code == "payment_terms":
                terms = flag.message.split("“", 1)[1].rstrip("”")
                self.store.learn_alias(order.customer_number, terms_key(terms), "accepted", user["login"])
                self.store.write_log(user["login"], "accepted terms", order_id, customer=order.customer_number, terms=terms)
        if len(draft.lines) != len(order.lines):
            return  # lines were added or removed, so which belongs to which is a guess
        for before, after in zip(draft.lines, order.lines):
            code = (before.source.customer_article or "").strip()
            if code and before.sku is None and len(key(code)) >= 3:
                self.store.learn_alias(order.customer_number, code, after.sku, user["login"])
                self.store.write_log(user["login"], "taught", order_id, customer=order.customer_number, code=code, sku=after.sku)

    def reject(self, order_id: int, user: dict, reason: str) -> None:
        self._must(user, "clerk", "manager")
        self._visible(order_id, user)
        if not self.store.claim(order_id, OPEN | {"failed", "shadow", "not_order"}, "rejected"):
            raise Conflict("This order is already closed.")
        self.store.update(order_id, note=reason or None)
        self.store.write_log(user["login"], "rejected", order_id, reason=reason)

    def set_mode(self, customer_number: str, mode: str, user: dict) -> None:
        self._must(user, "manager")
        if mode not in MODES:
            raise Conflict("Unknown mode.")
        if customer_number not in {c.number for c in self.erps.as_user(user["login"]).customers()}:
            raise Conflict("Unknown customer.")
        if mode == "auto":
            card = self.scorecard(customer_number)
            if not card["bar_met"]:
                raise Conflict("Not yet. Missing: " + ", ".join(card["missing"]) + ".")
        before = self.store.mode(customer_number)
        self.store.set_mode(customer_number, mode, user["login"])
        self.store.write_log(user["login"], "mode changed", customer=customer_number, before=before, after=mode)

    def set_cap(self, usd: float, user: dict) -> None:
        self._must(user, "manager")
        if not 0 <= usd <= 10_000:
            raise Conflict("The cap must be between 0 and 10,000 dollars.")
        before = self.store.cap()
        self.store.set_cap(usd)
        self.store.write_log(user["login"], "cost cap changed", before=before, after=usd)

    # ---------- shadow mode ----------

    def match_shadow(self) -> int:
        """Hold every waiting shadow order against what people have entered in the ERP since."""
        erp = self.erps.as_user(self.reader_login)
        taken = {(r["comparison"] or {}).get("reference") for r in self.store.list_orders({"compared"}, limit=10_000)}
        waiting = [(row, Draft.model_validate(row["draft"])) for row in reversed(self.store.list_orders({"shadow"}, limit=10_000))]
        entered = {number: erp.orders(number) for number in {row["customer_number"] for row, _ in waiting}}
        done = 0
        # every sure pair first, so that a guess can never take an order that belongs to another
        for same in (_same_number, _number_misread):
            for row, draft in waiting:
                since = datetime.fromisoformat(row["received_at"]).date()
                fits = [o for o in entered[row["customer_number"]]
                        if not (o.origin or "").startswith("orderdesk:") and o.reference not in taken
                        and (o.created_on is None or o.created_on >= since) and same(draft, o)]
                if not fits or (same is _number_misread and len(fits) > 1):
                    continue
                if not self.store.claim(row["id"], {"shadow"}, "compared"):
                    continue
                taken.add(fits[0].reference)
                self._record_comparison(row["id"], draft, fits[0], fits[0].created_by or "a clerk", fits[0].reference)
                done += 1
        return done

    def _record_comparison(self, order_id: int, draft: Draft, person: SalesOrder, by: str, reference: str | None = None) -> None:
        try:
            mine = draft.to_sales_order()
        except ValueError:
            mine = SalesOrder(customer_number=draft.customer_number or "", po_number=draft.po_number, delivery_date=draft.delivery_date,
                              address_code=draft.address_code,
                              lines=[OrderLine(sku=x.sku, quantity=x.quantity, unit_price=x.agreed_price or 0)
                                     for x in draft.lines if x.sku and x.quantity is not None])
        result = sc.compare(mine, person) | {"clean": draft.clean, "by": by, "reference": reference}
        self.store.update(order_id, comparison=result)
        self.store.write_log(AGENT, "compared", order_id, same=result["same"], clean=draft.clean, entered_by=by, reference=reference,
                             differences=[f for f in result["fields"] if not f["same"]])
        if draft.clean and not result["same"]:
            self._demote(draft.customer_number, order_id)

    def settle(self, order_id: int, right: str, user: dict) -> None:
        """A person decides who was right where agent and clerk differ."""
        self._must(user, "clerk", "manager")
        row = self._visible(order_id, user)
        comparison = row["comparison"]
        if not comparison or comparison["same"]:
            raise Conflict("There is no difference to settle.")
        if right not in {"agent", "person"}:
            raise Conflict("Say who was right.")
        if comparison.get("by") == user["login"] and user["role"] != "manager":
            raise NotAllowed("Someone other than the person who entered the order has to settle this.")
        self.store.update(order_id, comparison=comparison | {"right": right})
        self.store.write_log(user["login"], "settled", order_id, right=right)

    def _demote(self, customer_number: str | None, order_id: int) -> None:
        if customer_number and self.store.mode(customer_number) == "auto":
            self.store.set_mode(customer_number, "approve", AGENT)
            self.store.write_log(AGENT, "mode changed", order_id, customer=customer_number, before="auto", after="approve",
                                 reason="An order the agent was sure about turned out wrong.")

    def report_error(self, order_id: int, user: dict, reason: str) -> None:
        """An order the agent entered by itself was wrong. It counts, and the customer drops back to approval."""
        self._must(user, "clerk", "manager")
        row = self._visible(order_id, user)
        if row["status"] != "written" or row["comparison"]:
            raise Conflict("Only an order the agent entered on its own can be reported.")
        self.store.update(order_id, comparison={"fields": [{"field": "reported", "sku": None, "agent": None, "person": reason, "same": False}],
                                                "same": False, "right": "person", "clean": True, "by": user["login"], "reference": None})
        self.store.write_log(user["login"], "error reported", order_id, reason=reason)
        self._demote(row["customer_number"], order_id)

    def scorecard(self, customer_number: str | None = None) -> dict:
        rows = self.store.list_orders(customer_number=customer_number, limit=10_000)
        alone = sum(r["status"] == "written" and r["comparison"] is None for r in rows)
        return sc.scorecard(rows) | {"written_alone": alone}

    # ---------- who may see and do what ----------

    def _must(self, user: dict, *roles: str) -> None:
        if user["role"] not in roles:
            raise NotAllowed("Your role does not allow this.")

    def _visible(self, order_id: int, user: dict) -> dict:
        row = self.store.order(order_id)
        if row is None or not may_see(row, user):
            raise KeyError(order_id)  # the same answer for both, so ids give nothing away
        return row

    def _step(self, order_id: int, name: str) -> _Step:
        return _Step(self.store, order_id, name)


class _Step:
    def __init__(self, store: Store, order_id: int, name: str):
        self.store, self.order_id, self.name, self.detail, self.ms = store, order_id, name, "", 0

    def __enter__(self):
        self.started = time.monotonic()
        self.store.step(self.order_id, self.name, "running")

        def say(detail: str, ms: int = 0) -> None:
            self.detail, self.ms = detail, ms
        return say

    def __exit__(self, kind, error, trace):
        if kind is None:
            self.store.step(self.order_id, self.name, "done", self.detail, max(self.ms, _ms(self.started)))
        return False


def _same_number(draft: Draft, order: StoredOrder) -> bool:
    return bool(draft.po_number and order.po_number) and key(draft.po_number) == key(order.po_number)


def _number_misread(draft: Draft, order: StoredOrder) -> bool:
    """The order number may be the very thing the agent got wrong: nearly the same number, or none, and the same articles."""
    if {line.sku for line in draft.lines} != {line.sku for line in order.lines}:
        return False
    if draft.po_number and order.po_number:
        return fuzz.ratio(key(draft.po_number), key(order.po_number)) >= 80
    return {(x.sku, x.quantity) for x in draft.lines} == {(x.sku, x.quantity) for x in order.lines}


def may_see(row: dict, user: dict) -> bool:
    """A clerk sees their own customers' orders, and those nobody is responsible for yet."""
    return user["role"] in {"manager", "auditor"} or row["clerk"] in (None, user["login"])


def _count(n: int, what: str) -> str:
    return f"{n} {what}{'' if n == 1 else 's'}"


def _ms(started: float) -> int:
    return round((time.monotonic() - started) * 1000)
