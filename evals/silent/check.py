"""Compare what an email asked for with what the agent would enter, and count what nobody was told. See RULE.md.

    python -m evals.silent.check A            score set A from the recorded readings
    python -m evals.silent.check A --prompts DIR   write out what the model has to read
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from collections import Counter
from decimal import Decimal
from pathlib import Path

from rapidfuzz import fuzz

from evals.run import TODAY
from orderdesk.checks import build_draft
from orderdesk.demo.catalog import CUSTOMERS, READER
from orderdesk.demo.render import eml
from orderdesk.domain import Draft, ReadOrder, Severity
from orderdesk.erp.memory import MemoryErps
from orderdesk.gateway import fingerprint
from orderdesk.intake import open_file
from orderdesk.masking import Masker
from orderdesk.reader import build_messages, strict_schema

HERE = Path(__file__).parent
QUOTING = {"instruction", "payment_terms"}  # the questions that quote the customer
CONTACTS = [n for c in CUSTOMERS for n in c["contacts"]]
ALIASES = {c["number"]: c["aliases"] for c in CUSTOMERS}
# which question speaks about which part of an order
SPEAKS = {
    "customer": {"customer_unknown", "sender_unknown"},
    "order number": {"po_number_missing", "not_in_document", "duplicate", "several_orders"},
    "delivery date": {"date_unreadable", "date_past", "date_far", "date_asap", "split_delivery", "other_dates"},
    "delivery address": {"address_unknown"},
    "lines": {"no_lines", "line_missed", "several_orders", "article_twice", "not_an_order", "other_dates", "correction"},
    "article": {"article_unknown", "article_conflict", "article_discontinued", "correction"},
    "pieces": {"quantity_unreadable", "unit_unknown", "unit_missing", "quantity_unusual", "sum_mismatch", "stock_short", "article_unknown", "unit_ambiguous",
               "other_dates", "quantity_conflict", "correction"},
    "price": {"price_mismatch", "price_unreadable", "sum_mismatch", "erp_refused", "article_unknown"},
}

# A wish counts as told when a question quotes it. These questions name a wish without quoting it; set by hand before each set's first run.
ALSO = {"A09": {"currency"}, "A21": {"split_delivery", "article_twice"}, "A27": {"not_an_order"}, "A29": {"address_unknown"},
        "B22": {"split_delivery"}, "B28": {"not_an_order", "no_lines"}, "B32": {"price_mismatch"},
        "C11": {"currency"}, "C14": {"address_unknown"},
        "D15": {"address_unknown"}, "D32": {"currency"}}
QUOTED = {"A30": "free of charge"}  # and here a quoted wish names a price


def message(case: dict):
    content = eml(case["from"], case["subject"], case["body"], case["id"])
    return open_file(f"{case['id']}.eml", content)


def prompt(case: dict) -> tuple[str, str, dict]:
    messages, _ = build_messages(message(case), Masker(CONTACTS))
    schema = strict_schema(ReadOrder)
    return messages[0]["content"], "\n\n".join(b["text"] for b in messages[1]["content"]), schema


def told(draft: Draft, part: str, line: int | None = None, words: str | None = None, case_id: str = "") -> str:
    """`stop`, `note` or `silent` for one difference."""
    best = "silent"
    quoted = set(re.findall(r"\w+", " ".join(f.message for f in draft.flags if f.code in QUOTING).lower()))
    wanted = set(re.findall(r"\w+", (words or "").lower()))
    covered = len(wanted & quoted) >= 0.75 * len(wanted)  # one wish, quoted in two halves
    for f in draft.flags:
        if words is not None:
            names = f.code in QUOTING and (fuzz.partial_ratio(words.lower(), f.message.lower()) >= 80 or covered) or f.code in ALSO.get(case_id, ())
        else:
            names = f.code in SPEAKS[part] and (line is None or f.line is None or f.line == line)
            names = names or (f.code in {"unsure", "not_in_document"} and f.line == line and part.split()[-1] in f.message)
            names = names or (part == "price" and case_id in QUOTED and f.code == "instruction" and QUOTED[case_id] in f.message)
        if names:
            best = "stop" if f.severity is Severity.BLOCK else "note" if best == "silent" else best
    return best


def differences(asked: dict, draft: Draft, case_id: str) -> list[dict]:
    """Everything the prepared order has otherwise than the email, and whether someone is told."""
    out, unclear = [], set(asked.get("unclear", []))

    def hold(part: str, want, have, line: int | None = None) -> None:
        name = part if line is None else f"line {line + 1} {part}"
        if name in unclear or want != have:
            out.append({"what": name, "asked": "left open" if name in unclear else str(want), "prepared": str(have), "told": told(draft, part, line, case_id=case_id)})

    hold("customer", asked["customer"], draft.customer_number)
    hold("order number", asked["po"], draft.po_number)
    hold("delivery date", asked["delivery_date"], draft.delivery_date and draft.delivery_date.isoformat())
    hold("delivery address", asked["address"], draft.address_code)
    hold("lines", len(asked["lines"]), len(draft.lines))
    for i, (want, have) in enumerate(zip(asked["lines"], draft.lines)):
        hold("article", want["sku"], have.sku, i)
        hold("pieces", None if want["pieces"] is None else Decimal(str(want["pieces"])), have.quantity, i)
        if want.get("price_per_piece") is not None:
            hold("price", Decimal(str(want["price_per_piece"])).normalize(), have.agreed_price and have.agreed_price.normalize(), i)
        if want.get("delivery_date"):  # the ERP order carries one date
            hold("delivery date", want["delivery_date"], draft.delivery_date and draft.delivery_date.isoformat(), i)
    for wish in asked.get("other_wishes", []):
        out.append({"what": "wish", "asked": wish, "prepared": "not in the order", "told": told(draft, "", words=wish, case_id=case_id)})
    return out


def run(which: str) -> dict:
    cases = json.loads((HERE / f"set-{which}.json").read_text())
    readings = {r["id"]: r for r in map(json.loads, (HERE / f"readings-{which}.jsonl").read_text().splitlines())}
    erp = MemoryErps(TODAY).as_user(READER["login"])
    rows = []
    for case in cases:
        record = readings[case["id"]]
        if record["key"] != fingerprint(*prompt(case)):
            sys.exit(f"{case['id']}: the prompt, the schema or the email has changed since it was read. Read it again.")
        read = ReadOrder.model_validate(record["read"])
        draft = build_draft(read, message(case), erp, ALIASES, TODAY)
        found = differences(case["asked"], draft, case["id"]) if case["asked"] else []
        rows.append({"id": case["id"], "trap": case["trap"], "stopped": not draft.clean, "differences": found,
                     "flags": sorted({f.code for f in draft.flags if f.severity is Severity.BLOCK})})
    count = Counter(d["told"] for r in rows for d in r["differences"])
    plain = [r for r in rows if not r["trap"]]
    return {"set": which, "emails": len(rows), "with a trap": len(rows) - len(plain), "differences": sum(count.values()), "told": count["stop"],
            "only noted": count["note"], "silent": count["silent"], "orders with a silent difference": sum(any(
                d["told"] == "silent" for d in r["differences"]) for r in rows),
            "went in alone, only noted": sum(not r["stopped"] and any(d["told"] == "note" for d in r["differences"]) for r in rows),
            "plain orders": len(plain), "plain orders stopped": sum(r["stopped"] for r in plain), "orders": rows}


def main() -> None:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("set", choices=["A", "B", "C", "D"])
    p.add_argument("--prompts", type=Path)
    p.add_argument("--readings", type=Path, help="folder with one answer per email, to be recorded")
    p.add_argument("--check", action="store_true")
    a = p.parse_args()
    cases = json.loads((HERE / f"set-{a.set}.json").read_text())
    if a.prompts:
        a.prompts.mkdir(parents=True, exist_ok=True)
        system, _, schema = prompt(cases[0])
        (a.prompts / "INSTRUCTIONS.txt").write_text(system + "\n\nAnswer with one JSON object that fits this schema:\n" + json.dumps(schema, indent=1))
        for c in cases:
            (a.prompts / f"{c['id']}.txt").write_text(prompt(c)[1])
        return
    if a.readings:
        rows = [{"id": c["id"], "key": fingerprint(*prompt(c)), "read": ReadOrder.model_validate_json(
            (a.readings / f"{c['id']}.json").read_text()).model_dump(mode="json")} for c in cases]
        (HERE / f"readings-{a.set}.jsonl").write_text("".join(json.dumps(r, ensure_ascii=False) + "\n" for r in rows))
    result = run(a.set)
    for r in result["orders"]:
        for d in r["differences"]:
            if d["told"] != "stop":
                print(f"{d['told']:7}{r['id']:8}{d['what']}: asked {d['asked']!r}, prepared {d['prepared']!r}  [{', '.join(r['flags'])}]")
        if not r["trap"] and r["stopped"]:
            print(f"needless {r['id']}: {r['flags']}")
    print(json.dumps({k: v for k, v in result.items() if k != "orders"}, indent=1))
    path, text = HERE / f"result-{a.set}.json", json.dumps(result, indent=1, ensure_ascii=False) + "\n"
    if a.check:
        sys.exit(0 if path.read_text() == text else "The result differs from the committed one.")
    path.write_text(text)


if __name__ == "__main__":
    main()
