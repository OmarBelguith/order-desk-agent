"""Give the demo a past: made-up orders go through the agent for real, and a simulated clerk enters the same orders in the ERP.

    python scripts/demo_history.py

Uses the same settings as the app (ORDERDESK_DB, ORDERDESK_ERP, ...) and real model calls, about 40 of them, for
roughly 3 US cents. The clerk makes one typing mistake on purpose, so there is a difference to settle.
"""

from __future__ import annotations

import sys
from concurrent.futures import ThreadPoolExecutor
from datetime import date
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from orderdesk.app import desk_from_environment  # noqa: E402
from orderdesk.demo.history import past_orders  # noqa: E402

PLAN = {"10014": 22, "10027": 12, "20011": 5}  # customer number -> past orders


def main() -> None:
    desk = desk_from_environment()
    today = date.today()
    past = list(past_orders(PLAN, mistake=("10027", 4), day_of=lambda n, of: today))
    with ThreadPoolExecutor(4) as pool:
        ids = list(pool.map(lambda p: desk.receive("order.eml", p.mail, by="demo history", wait=True)[0], past))
    for p in past:
        desk.erps.as_user(p.clerk).create_order(p.order, origin="")
    print(len(ids), "orders read,", desk.match_shadow(), "compared")
    for number in PLAN:
        card = desk.scorecard(number)
        print(number, {k: card[k] for k in ("compared", "clean", "clean_right", "field_accuracy", "bar_met", "missing")})


if __name__ == "__main__":
    main()
