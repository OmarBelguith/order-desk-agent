"""Score the agent on the test orders.

    python -m evals.run                         replay the recorded model answers; free, used in CI
    python -m evals.run --live --max-usd 0.10   ask the model for answers that are not recorded yet

A recorded answer belongs to one model, prompt, schema and document. Change any of
them and the replay stops with an error until the answers are recorded again, so
the published number always belongs to the code next to it.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import sys
import threading
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from datetime import date
from pathlib import Path

from orderdesk.checks import build_draft
from orderdesk.demo.catalog import CUSTOMERS, READER
from orderdesk.demo.sap import SapStandIn, serving, settings
from orderdesk.domain import Draft, ReadOrder, Severity
from orderdesk.erp.base import Erps
from orderdesk.erp.memory import MemoryErps
from orderdesk.erp.sap import SapErps, SapSettings
from orderdesk.gateway import CapReached, Gateway, Reply
from orderdesk.intake import open_file
from orderdesk.masking import Masker
from orderdesk.reader import ReadFailed, read_order
from orderdesk.scorecard import wilson_lower

HERE = Path(__file__).parent
TODAY = date(2027, 1, 4)
DEFAULT_MODEL = "anthropic/claude-haiku-5.5"


class Limit:
    """Stops before the run can cost more than was allowed."""

    def __init__(self, usd: float):
        self.usd, self.held, self.lock = usd, {}, threading.Lock()

    def reserve(self, usd: float) -> int:
        with self.lock:
            if sum(self.held.values()) + usd > self.usd:
                raise CapReached(f"The run's limit of ${self.usd:.2f} does not cover another call.")
            self.held[len(self.held)] = usd
            return len(self.held) - 1

    def settle(self, reservation: int, usd: float) -> None:
        with self.lock:
            self.held[reservation] = usd


class Recorder:
    """Stands in for the gateway: answers from the recording, or asks and records."""

    def __init__(self, model: str, live: bool, max_usd: float):
        self.path = HERE / "recordings" / f"{model.replace('/', '_')}.jsonl"
        self.known = {}
        if self.path.exists():
            self.known = {r["key"]: r for r in map(json.loads, self.path.read_text().splitlines())}
        self.used: dict[str, dict] = {}
        self.limit = Limit(max_usd)
        self.gateway = Gateway(model, self.limit) if live else None
        self.model, self.lock, self.case = model, threading.Lock(), threading.local()

    def complete(self, messages, schema_name, schema, model=None) -> Reply:
        def without_pixels(value):  # image bytes depend on library versions; the file's own hash stands in for them
            if isinstance(value, dict):
                return {k: "image" if k == "url" else without_pixels(v) for k, v in value.items()}
            return [without_pixels(v) for v in value] if isinstance(value, list) else value

        material = json.dumps([self.model, without_pixels(messages), schema, self.case.file], sort_keys=True)
        key = hashlib.sha256(material.encode()).hexdigest()[:24]
        record = self.known.get(key)
        if record is None:
            if self.gateway is None:
                sys.exit(f"No recorded answer for {self.case.name} with {self.model}. The prompt, schema or document has changed: "
                         "run again with --live to record new answers.")
            r = self.gateway.complete(messages, schema_name, schema)
            record = {"key": key, "case": self.case.name, "text": r.text, "cost_usd": r.cost_usd, "ms": r.ms}
        with self.lock:
            self.used[key] = record
            self.known[key] = record
        return Reply(record["text"], self.model, record["cost_usd"], record["ms"])

    def save(self) -> None:
        self.path.parent.mkdir(exist_ok=True)
        rows = sorted(self.used.values(), key=lambda r: r["case"])
        self.path.write_text("".join(json.dumps(r, ensure_ascii=False) + "\n" for r in rows))


def judge(answer: dict, read: ReadOrder | None, draft: Draft | None) -> dict:
    """Compare one result with the clerk's answer."""
    if read is None:
        return {"outcome": "failed", "fields": {}, "wrong": ["no answer"], "flags": []}
    flags = sorted({f.code for f in draft.flags if f.severity is Severity.BLOCK})
    if answer["kind"] in ("quote_request", "other"):
        right = read.kind in ("quote_request", "other")
        return {"outcome": "right, no order" if right else "wrong, unnoticed" if draft.clean else "asked, wrong reason",
                "fields": {"kind": right}, "wrong": [] if right else [f"kind {read.kind}"], "flags": flags}
    fields = {"kind": read.kind == answer["kind"], "customer": draft.customer_number == answer["customer"],
              "order number": draft.po_number == answer["po"]}
    if answer["kind"] == "order":
        fields["delivery date"] = (draft.delivery_date.isoformat() if draft.delivery_date else None) == answer["due"]
        fields["delivery address"] = draft.address_code == answer["address"] or "address_unknown" in answer["ask"]
        fields["number of lines"] = len(draft.lines) == len(answer["lines"])
        for i, ((sku, quantity), line) in enumerate(zip(answer["lines"], draft.lines), 1):
            open_article = line.sku is None and sku in line.candidates and "article_unknown" in answer["ask"]
            fields[f"article {i}"] = line.sku == sku or open_article
            if not open_article and "unit_missing" not in answer["ask"]:
                fields[f"quantity {i}"] = line.quantity == quantity
    wrong = [name for name, ok in fields.items() if not ok]
    if draft.clean:
        outcome = "wrong, unnoticed" if wrong or answer["ask"] else "right, untouched"
    elif not answer["ask"]:
        outcome = "asked needlessly"
    else:
        outcome = "asked, right reason" if set(answer["ask"]) <= set(flags) else "asked, wrong reason"
    return {"outcome": outcome, "fields": fields, "wrong": wrong, "flags": flags}


def run(model: str, split: str, live: bool, max_usd: float, erps: Erps | None = None) -> dict:
    cases = [c for c in json.loads((HERE / "answers.json").read_text()) if split in ("all", c["split"])]
    recorder = Recorder(model, live, max_usd)
    reader = (erps or MemoryErps(TODAY)).as_user(READER["login"])
    aliases = {c["number"]: c["aliases"] for c in CUSTOMERS}
    contacts = [n for c in CUSTOMERS for n in c["contacts"]]

    def one(case: dict) -> dict:
        content = (HERE / "files" / f"{case['name']}.eml").read_bytes()
        recorder.case.name, recorder.case.file = case["name"], hashlib.sha256(content).hexdigest()
        incoming = open_file(f"{case['name']}.eml", content)
        read = draft = None
        cost = ms = 0
        try:
            result = read_order(incoming, recorder, Masker(contacts))
            read, cost, ms = result.order, result.cost_usd, result.ms
            draft = build_draft(read, incoming, reader, aliases, TODAY)
        except ReadFailed:
            pass
        return {"name": case["name"], "split": case["split"], "form": case["form"], "about": case["about"], "ask": case["answer"]["ask"],
                "cost_usd": cost, "ms": ms} | judge(case["answer"], read, draft)

    try:
        with ThreadPoolExecutor(5) as pool:
            results = list(pool.map(one, cases))
    finally:
        if live:
            keep = {r["key"]: r for r in recorder.known.values()} if split != "all" else {}
            recorder.used = keep | recorder.used
            recorder.save()
    return {"model": model, "split": split} | summary(results) | {"cases": results}


def summary(results: list[dict]) -> dict:
    outcomes = Counter(r["outcome"] for r in results)
    to_pass = [r for r in results if not r["ask"] and r["outcome"] != "right, no order"]
    clean = outcomes["right, untouched"] + outcomes["wrong, unnoticed"]
    fields = [ok for r in results for ok in r["fields"].values()]
    ms = sorted(r["ms"] for r in results)
    return {"orders": len(results), "outcomes": dict(outcomes.most_common()), "wrong_unnoticed": outcomes["wrong, unnoticed"],
            "untouched": outcomes["right, untouched"], "should_be_untouched": len(to_pass), "sure": clean,
            "supported_accuracy_when_sure": round(wilson_lower(outcomes["right, untouched"], clean), 3),
            "fields_right": sum(fields), "fields": len(fields), "cost_per_order_usd": round(sum(r["cost_usd"] for r in results) / len(results), 6),
            "median_seconds": round(ms[len(ms) // 2] / 1000, 1)}


def main() -> None:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--model", default=DEFAULT_MODEL)
    p.add_argument("--split", choices=["dev", "held-out", "all"], default="all")
    p.add_argument("--live", action="store_true")
    p.add_argument("--max-usd", type=float, default=0.10)
    p.add_argument("--check", action="store_true", help="fail if the result differs from the committed one")
    p.add_argument("--quiet", action="store_true")
    p.add_argument("--erp", choices=["memory", "sap"], default="memory", help="sap: go through the SAP connector and its stand-in")
    a = p.parse_args()
    if a.erp == "sap":
        with serving(SapStandIn(TODAY)) as (_, url):
            result = run(a.model, a.split, a.live, a.max_usd, SapErps(SapSettings(**settings(url))))
    else:
        result = run(a.model, a.split, a.live, a.max_usd)
    if not a.quiet:
        for r in result["cases"]:
            if r["outcome"] not in ("right, untouched", "asked, right reason", "right, no order") or r["wrong"]:
                print(f"{r['outcome']:22} {r['name']:26} wrong: {', '.join(r['wrong']) or '-'}; asked: {', '.join(r['flags']) or '-'}")
    print(json.dumps({k: v for k, v in result.items() if k != "cases"}, indent=1))
    if a.split != "all":
        return
    path = HERE / "results" / f"{a.model.replace('/', '_')}.json"
    text = json.dumps(result, indent=1, ensure_ascii=False) + "\n"
    if a.check:
        if not path.exists() or path.read_text() != text:
            sys.exit(f"The result differs from {path.relative_to(HERE.parent)}. If the change is intended, run without --check and commit it.")
        print("Same as the committed result.")
    else:
        path.parent.mkdir(exist_ok=True)
        path.write_text(text)


if __name__ == "__main__":
    main()
