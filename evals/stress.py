"""What happens when the page is barely readable: are misreadings caught, or do they reach the ERP?

    python -m evals.stress                      replay the recorded answers
    python -m evals.stress --second             the same with the second reader, also recorded
    python -m evals.stress --live --max-usd 0.10

Six orders, each scanned at four levels of damage. The question is not how much the
model can read. It is whether any order it misread would have gone through unasked.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from orderdesk.checks import build_draft
from orderdesk.demo import render
from orderdesk.demo.catalog import CUSTOMERS, READER
from orderdesk.erp.memory import MemoryErps
from orderdesk.intake import open_file
from orderdesk.masking import Masker
from orderdesk.reader import ReadFailed, read_order
from orderdesk.second_reader import page

from .cases import MAILBOX, pieces, spec
from .run import DEFAULT_MODEL, TODAY, Recorder

HERE = Path(__file__).parent
DAMAGE = {"light": 1.5, "medium": 2.6, "heavy": 3.4, "extreme": 4.3}
FULL = "pos theirs ours desc qty unit price per sum"
ORDERS = [
    ("10014", "de", "WH-27-0101", [("SK-0933-0840-ZN", 1800, "piece"), ("MU-0934-0800-ZN", 3500, "piece")], FULL),
    ("10027", "de", "4500018901", [("SK-0912-0616-ZN", 6500, "piece"), ("BO-0338-0850-HS", 30, "piece")], "pos theirs desc qty unit price per sum"),
    ("30025", "en", "PO-77318", [("SK-0933-1040-ZN", 1300, "piece"), ("SB-0125-1050-ZN", 8500, "piece")], "pos theirs desc qty unit price per sum"),
    ("20011", "fr", "CF-2027-063", [("HS-0450-0060-ZN", 3600, "piece"), ("HS-0460-0120-ZN", 700, "piece")], "pos ours desc qty unit price sum"),
    ("10058", "de", "B-2027-068", [("KB-0200-0036-SW", 8300, "piece"), ("DU-0008-0040-NY", 1600, "piece")], "pos theirs desc qty unit price sum"),
    ("10014", "de", "WH-27-0136", [("SK-0933-1040-ZN", 700, "piece"), ("SB-0125-0840-ZN", 8000, "piece")], "pos ours desc qty unit"),
]


def build() -> None:
    (HERE / "stress").mkdir(exist_ok=True)
    for n, (customer, language, po, items, columns) in enumerate(ORDERS):
        s = spec(customer, language, po, items, columns, basis=100 if "per" in columns else 1, due_shown=render.day(TODAY.replace(day=25), language))
        for level, damage in DAMAGE.items():
            (HERE / "stress" / f"{n}-{level}.pdf").write_bytes(render.scan(render.pdf(s), n * 10 + 3, damage, quality=25))


def main() -> None:
    p = argparse.ArgumentParser()
    p.add_argument("--model", default=DEFAULT_MODEL)
    p.add_argument("--live", action="store_true")
    p.add_argument("--build", action="store_true")
    p.add_argument("--second", action="store_true")
    p.add_argument("--max-usd", type=float, default=0.10)
    a = p.parse_args()
    if a.build:
        build()
    recorder = Recorder(a.model, a.live, a.max_usd)
    recorder.path = recorder.path.with_name("stress_" + recorder.path.name)
    if recorder.path.exists():
        recorder.known = {r["key"]: r for r in map(json.loads, recorder.path.read_text().splitlines())}
    again = json.loads((HERE / "second" / "stress.json").read_text()) if a.second else {}
    erp = MemoryErps(TODAY).as_user(READER["login"])
    aliases = {c["number"]: c["aliases"] for c in CUSTOMERS}

    def one(job) -> tuple[str, str, list[str], list[str]]:
        n, level = job
        customer, language, po, items, columns = ORDERS[n]
        content = (HERE / "stress" / f"{n}-{level}.pdf").read_bytes()
        recorder.case.name, recorder.case.file = f"{n}-{level}", hashlib.sha256(content).hexdigest()
        incoming = open_file(f"{po}.pdf", content, MAILBOX[customer])
        incoming.subject = ""  # the file name would give the order number away
        incoming.parts[0].name = "scan.pdf"
        try:
            read = read_order(incoming, recorder, Masker()).order
        except ReadFailed:
            return level, "asked, misread", ["no answer"], []
        draft = build_draft(read, incoming, erp, aliases, TODAY, second=[page(x) for x in again.get(f"{n}-{level}", [])])
        wanted = pieces(spec(customer, language, po, items, columns))
        got = [(x.sku, x.quantity) for x in draft.lines]
        wrong = [f"{w} read as {g}" for w, g in zip(wanted, got) if w != g] + ([] if len(wanted) == len(got) else ["number of lines"])
        wrong += [] if draft.po_number == po else [f"order number {po} read as {draft.po_number}"]
        wrong += [] if str(draft.delivery_date) == "2027-01-25" else [f"date read as {draft.delivery_date}"]
        kind = ("sure" if draft.clean else "asked") + (", misread" if wrong else ", read right")
        return level, kind, wrong, sorted({f.code for f in draft.flags if f.severity == "block"})

    jobs = [(n, level) for level in DAMAGE for n in range(len(ORDERS))]
    with ThreadPoolExecutor(5) as pool:
        results = list(pool.map(one, jobs))
    if a.live:
        recorder.save()
    kinds = ["sure, read right", "asked, read right", "asked, misread", "sure, misread"]
    print("| Damage | " + " | ".join(kinds) + " |\n|---|" + "--:|" * len(kinds))
    for level in DAMAGE:
        print(f"| {level} | " + " | ".join(str(sum(r[0] == level and r[1] == k for r in results)) for k in kinds) + " |")
    print()
    for (n, _), (level, kind, wrong, flags) in zip(jobs, results):
        if wrong:
            print(f"order {n}, {level}: {kind}. {'; '.join(wrong)}. Asked: {', '.join(flags) or 'nothing'}")
    if slipped := [r for r in results if r[1] == "sure, misread"]:
        sys.exit(f"{len(slipped)} misread orders would have gone through.")


if __name__ == "__main__":
    main()
