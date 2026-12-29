"""Give the demo a past: made-up orders go through the agent for real, and a simulated clerk enters the same orders in the ERP.

    python scripts/demo_history.py

Uses the same settings as the app (ORDERDESK_DB, ORDERDESK_ERP, ...) and real model calls, about 40 of them, for
roughly 3 US cents. The clerk makes one typing mistake on purpose, so there is a difference to settle.
"""

from __future__ import annotations

import random
import sys
from concurrent.futures import ThreadPoolExecutor
from datetime import date, timedelta
from decimal import Decimal
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from orderdesk.app import desk_from_environment  # noqa: E402
from orderdesk.demo import gallery, render  # noqa: E402
from orderdesk.demo.catalog import CUSTOMERS  # noqa: E402
from orderdesk.domain import OrderLine, SalesOrder  # noqa: E402

PLAN = {"10014": 22, "10027": 12, "20011": 5}  # customer number -> past orders
CLERK_MISTAKE = ("10027", 4)  # this customer's fifth order is entered with a wrong quantity


def main() -> None:
    desk = desk_from_environment()
    rng = random.Random(7)
    today = date.today()
    jobs = []
    for customer in CUSTOMERS:
        for n in range(PLAN.get(customer["number"], 0)):
            codes = {sku: code for code, sku in customer["aliases"].items()}
            items = []
            for sku in rng.sample(sorted(codes), rng.randint(1, min(3, len(codes)))):
                pack = gallery.BY_SKU[sku]["pack"]
                items.append((sku, pack * rng.randint(1, max(1, min(9, customer["usual"][sku] // pack))), "piece"))
            po = f"{customer['number'][-2:]}-{rng.randint(10000, 99999)}"
            due = today + timedelta(days=rng.randint(10, 40))
            language = {"2": "fr", "3": "en"}.get(customer["number"][0], "de")
            spec = gallery._spec(customer["number"], language, po, items, "pos theirs desc qty unit price per sum", today,
                                 basis=100, layout=n % 3, due_shown=render.day(due, language))
            document = render.pdf(spec)
            if n % 7 == 3:
                document = render.scan(document, n)
            mail = render.eml(f"einkauf@{customer['domains'][0]}", po, "Siehe Anhang." if language == "de" else "Voir pièce jointe.", f"history-{po}",
                              [(f"{po}.pdf", document)])
            lines = [OrderLine(sku=x["sku"], quantity=Decimal(x["quantity"]), unit_price=x["price"])
                     for x in ({"sku": i[0]} | line for i, line in zip(items, spec["lines"]))]
            if (customer["number"], n) == CLERK_MISTAKE:
                lines[0].quantity *= 10
            jobs.append((mail, customer["clerk"], SalesOrder(customer_number=customer["number"], po_number=po, delivery_date=due,
                                                             address_code=customer["addresses"][0]["code"], lines=lines)))
    with ThreadPoolExecutor(4) as pool:
        ids = list(pool.map(lambda job: desk.receive("order.eml", job[0], by="demo history", wait=True)[0], jobs))
    for _, clerk, order in jobs:
        desk.erps.as_user(clerk).create_order(order, origin="")
    print(len(ids), "orders read,", desk.match_shadow(), "compared")
    for number in PLAN:
        card = desk.scorecard(number)
        print(number, {k: card[k] for k in ("compared", "clean", "clean_right", "field_accuracy", "bar_met", "missing")})


if __name__ == "__main__":
    main()
