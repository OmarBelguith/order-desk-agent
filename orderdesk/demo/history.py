"""Past orders for the demo: what the customers sent, and what a simulated clerk entered for each."""

from __future__ import annotations

import random
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from datetime import date, timedelta
from decimal import Decimal

from ..domain import OrderLine, SalesOrder
from . import gallery, render
from .catalog import CUSTOMERS

GREETING = {"de": "Siehe Anhang.", "en": "Please see attached.", "fr": "Voir pièce jointe."}


@dataclass
class Past:
    day: date
    mail: bytes
    clerk: str
    order: SalesOrder  # as the clerk typed it


def past_orders(plan: dict[str, int], mistake: tuple[str, int], day_of: Callable[[int, int], date], scans: bool = True) -> Iterator[Past]:
    """`plan` is customer number -> orders. The clerk gets one quantity wrong: order `mistake[1]` of customer `mistake[0]`."""
    rng = random.Random(7)
    for customer in CUSTOMERS:
        number, codes = customer["number"], {sku: code for code, sku in customer["aliases"].items()}
        for n in range(plan.get(number, 0)):
            today = day_of(n, plan[number])
            items = []
            for sku in rng.sample(sorted(codes), rng.randint(1, min(3, len(codes)))):
                pack = gallery.BY_SKU[sku]["pack"]
                items.append((sku, pack * rng.randint(1, max(1, min(9, customer["usual"][sku] // pack))), "piece"))
            po = f"{number[-2:]}-{rng.randint(10000, 99999)}"
            due = today + timedelta(days=rng.randint(10, 40))
            language = {"2": "fr", "3": "en"}.get(number[0], "de")
            spec = gallery._spec(number, language, po, items, "pos theirs desc qty unit price per sum", today,
                                 basis=100, layout=n % 3, due_shown=render.day(due, language))
            document = render.pdf(spec)
            if scans and n % 7 == 3:
                document = render.scan(document, n)
            mail = render.eml(f"{'einkauf' if language == 'de' else 'orders'}@{customer['domains'][0]}", po, GREETING[language], f"history-{po}",
                              [(f"{po}.pdf", document)])
            lines = [OrderLine(sku=sku, quantity=Decimal(quantity), unit_price=line["price"])
                     for (sku, quantity, _), line in zip(items, spec["lines"])]
            if (number, n) == mistake:
                lines[0].quantity *= 10
            yield Past(today, mail, customer["clerk"],
                       SalesOrder(customer_number=number, po_number=po, delivery_date=due, address_code=customer["addresses"][0]["code"], lines=lines))
