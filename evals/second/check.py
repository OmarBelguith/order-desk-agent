"""Two readers on 64 scans without prices: what may go through, and is any of it wrong?

    python -m evals.second.check                 replay the recorded readings, and plant mistakes in them
    python -m evals.second.check --build DIR     draw the 64 scans again
    python -m evals.second.check --read DIR      read them with the installed second reader, on this machine

The rule is in RULE.md. The model's readings come from Claude Haiku 5.5, run as a
subagent with the production prompt and the picture, not through the paid API.
"""

from __future__ import annotations

import argparse
import copy
import json
import random
import re
import sys
from collections import Counter, defaultdict
from datetime import timedelta
from pathlib import Path

from orderdesk.checks import build_draft
from orderdesk.demo import render
from orderdesk.demo.catalog import ARTICLES, CUSTOMERS, READER
from orderdesk.domain import ReadOrder
from orderdesk.erp.memory import MemoryErps
from orderdesk.intake import Incoming, Part, open_file
from orderdesk.second_reader import SecondReader, page, unconfirmed

from ..cases import MAILBOX, spec
from ..run import TODAY

HERE = Path(__file__).parent
SCANS = [json.loads(line) for line in (HERE / "scans.jsonl").read_text().splitlines()]
ALIASES = {c["number"]: c["aliases"] for c in CUSTOMERS}
SKUS = [a["sku"] for a in ARTICLES]
CONFUSED = {"0": "68", "1": "74", "2": "7", "3": "85", "4": "19", "5": "36", "6": "58", "7": "12", "8": "36", "9": "04"}
MISTAKES = ("quantity", "position or size taken for the quantity", "unit", "order number", "date", "article", "line left out", "quantities swapped", "line entered twice")


def build(folder: Path) -> None:
    rng = random.Random(77)
    number = {"10014": "WH-27-", "10027": "45000", "30025": "PO-", "20011": "CF-2027-", "10058": "B-2027-"}
    levels = [1.0, 1.5, 2.0, 2.6] * 16
    rng.shuffle(levels)
    folder.mkdir(parents=True, exist_ok=True)
    for scan, damage in zip(SCANS, levels, strict=True):
        customer = rng.choice(list(number))
        language = {"3": "en", "2": "fr"}.get(customer[0], "de")
        known = set(ALIASES[customer].values())
        skus = rng.sample(sorted(known), min(rng.choice([1, 2, 3]), len(known)))
        items = [(s, rng.choice([rng.randint(2, 95) * 100, rng.randint(10, 99) * 50]), "piece") for s in skus]
        columns = rng.choice(["pos ours desc qty unit", "pos theirs desc qty unit", "pos theirs ours desc qty unit"])
        po = number[customer] + "".join(rng.choice("0123456789") for _ in range(5 if customer in ("10027", "30025") else 4))
        due = TODAY + timedelta(days=rng.randint(8, 45))
        if (customer, po, due.isoformat(), damage) != (scan["customer"], scan["po"], scan["due"], scan["damage"]):
            sys.exit(f"{scan['name']} is not the scan the readings belong to.")
        s = spec(customer, language, po, items, columns, due_shown=render.day(due, language))
        content = render.scan(render.pdf(s), rng.randint(1, 10**6), damage, quality=rng.choice([25, 60]))
        (folder / f"{scan['name']}.pdf").write_bytes(content)


def planted(read: ReadOrder, customer: str, rng: random.Random):
    def digit(text: str) -> str:
        i = rng.choice([i for i, c in enumerate(text) if c.isdigit()])
        return text[:i] + rng.choice(CONFUSED[text[i]]) + text[i + 1:]

    for what in MISTAKES:
        x = copy.deepcopy(read)
        line = rng.choice(x.lines)
        if what == "quantity":
            line.quantity = digit(line.quantity)
        elif what == "position or size taken for the quantity":
            line.quantity = rng.choice([line.position or "1", *re.findall(r"\d+", line.description or "")])
        elif what == "unit":
            line.unit = "Karton" if line.unit != "Karton" else "Stk"
        elif what == "order number":
            x.po_number = digit(x.po_number)
        elif what == "date":
            x.delivery_date = digit(x.delivery_date)
        elif what == "article":
            codes = ALIASES[customer] if line.customer_article else SKUS
            other = rng.choice(sorted(c for c in codes if c not in (line.customer_article, line.supplier_article)))
            if line.customer_article:
                line.customer_article = other
                line.supplier_article = line.supplier_article and ALIASES[customer][other]
            else:
                line.supplier_article = other
        elif what == "line entered twice":
            x.lines.append(copy.deepcopy(line))
        elif len(x.lines) < 2 or (what == "quantities swapped" and x.lines[0].quantity == x.lines[1].quantity):
            continue
        elif what == "line left out":
            x.lines.remove(line)
        else:
            x.lines[0].quantity, x.lines[1].quantity = x.lines[1].quantity, x.lines[0].quantity
        yield what, x


def main() -> None:
    p = argparse.ArgumentParser()
    p.add_argument("--build", type=Path)
    p.add_argument("--read", type=Path)
    a = p.parse_args()
    if a.build:
        return build(a.build)
    reader = SecondReader(threads=4) if a.read else None
    erp = MemoryErps(TODAY).as_user(READER["login"])
    rng = random.Random(5)
    table, mistakes, wrong = defaultdict(Counter), defaultdict(Counter), []
    for scan in SCANS:
        read = ReadOrder.model_validate(scan["model"])
        pages = [page(x) for x in scan["second"]]
        if reader:
            pages = reader(open_file("scan.pdf", (a.read / f"{scan['name']}.pdf").read_bytes()))
        incoming = Incoming(sender=MAILBOX[scan["customer"]], parts=[Part("scan.pdf", "application/pdf", b"", images=[b"seen"])])
        alone = build_draft(read, incoming, erp, ALIASES, TODAY)
        both = build_draft(read, incoming, erp, ALIASES, TODAY, second=pages)
        right = (both.po_number == scan["po"] and str(both.delivery_date) == scan["due"]
                 and [[x.sku, int(x.quantity or 0)] for x in both.lines] == scan["items"])
        row = table[scan["damage"]]
        row["scans"] += 1
        row["model alone"] += alone.clean
        row["two readers"] += both.clean
        row["wrong"] += both.clean and not right
        if both.clean and not right:
            wrong.append(scan["name"])
        for _ in range(5):
            for what, x in planted(read, scan["customer"], rng):
                mistakes[what]["planted"] += 1
                if not unconfirmed(x, pages, known=[*SKUS, *ALIASES[scan["customer"]]]):
                    mistakes[what]["confirmed"] += 1
                    wrong.append(f"{scan['name']}, planted: {what}")
    print("| Damage | Scans | Through with the model alone | Through with two readers | Wrong among them |\n|---|--:|--:|--:|--:|")
    for damage, row in sorted(table.items()):
        print(f"| {damage} | {row['scans']} | {row['model alone']} | {row['two readers']} | {row['wrong']} |")
    print("\n| Planted mistake | Planted | Confirmed by the second reader |\n|---|--:|--:|")
    for what, row in mistakes.items():
        print(f"| {what} | {row['planted']} | {row['confirmed']} |")
    print(f"| all | {sum(r['planted'] for r in mistakes.values())} | {sum(r['confirmed'] for r in mistakes.values())} |")
    if wrong:
        sys.exit("Wrong and through: " + "; ".join(wrong))
    if 2 * (table[1.0]["two readers"] + table[1.5]["two readers"]) < table[1.0]["scans"] + table[1.5]["scans"]:
        sys.exit("Fewer than half of the light scans went through.")


if __name__ == "__main__":
    main()
