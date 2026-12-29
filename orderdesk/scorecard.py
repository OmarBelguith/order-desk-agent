"""How good is the agent, measured against people, and what may it do on its own."""

from __future__ import annotations

import math
from collections import Counter
from datetime import datetime

from .domain import SalesOrder

BAR_ORDERS = 20  # compared orders before the agent may write alone
BAR_CLEAN = 10  # of those, how many it was sure about


def compare(agent: SalesOrder | None, person: SalesOrder) -> dict:
    """Field by field. Lines are paired by article, so a different order of lines is no difference."""
    fields: list[dict] = []

    def add(kind: str, mine, theirs, sku: str | None = None) -> None:
        fields.append({"field": kind, "sku": sku, "agent": None if mine is None else str(mine), "person": None if theirs is None else str(theirs),
                       "same": mine == theirs})

    def by_sku(order: SalesOrder | None) -> dict[str, tuple]:
        out: dict[str, list] = {}
        for line in order.lines if order else []:
            entry = out.setdefault(line.sku, [0, set()])
            entry[0] += line.quantity
            entry[1].add(line.unit_price)
        return {sku: (q, min(p) if len(p) == 1 else None) for sku, (q, p) in out.items()}

    add("customer", agent and agent.customer_number, person.customer_number)
    add("order number", (agent and agent.po_number or "").strip() or None, (person.po_number or "").strip() or None)
    add("delivery date", agent and agent.delivery_date, person.delivery_date)
    add("delivery address", agent and agent.address_code, person.address_code)
    mine, theirs = by_sku(agent), by_sku(person)
    for sku in sorted(set(mine) | set(theirs)):
        add("article", sku if sku in mine else None, sku if sku in theirs else None, sku)
        if sku in mine and sku in theirs:
            add("quantity", _plain(mine[sku][0]), _plain(theirs[sku][0]), sku)
            add("price", _plain(mine[sku][1]), _plain(theirs[sku][1]), sku)
    return {"fields": fields, "same": all(f["same"] for f in fields), "right": None}


def _plain(number):
    return None if number is None else f"{number.normalize():f}"


def wilson_lower(right: int, total: int, z: float = 1.96) -> float:
    """The accuracy this many results support, at 95% confidence. 20 out of 20 supports 84%, not 100%."""
    if total == 0:
        return 0.0
    p = right / total
    centre = p + z * z / (2 * total)
    spread = z * math.sqrt(p * (1 - p) / total + z * z / (4 * total * total))
    return max(0.0, (centre - spread) / (1 + z * z / total))


def agent_was_right(comparison: dict) -> bool:
    """A difference counts against the agent until a person says it was the clerk's mistake."""
    return comparison["same"] or comparison.get("right") == "agent"


def unsettled(comparison: dict | None) -> bool:
    """The agent was sure, the clerk entered something else, and nobody has said yet who was right."""
    return bool(comparison) and comparison["clean"] and not comparison["same"] and not comparison.get("right")


def scorecard(rows: list[dict]) -> dict:
    """`rows` are orders with a comparison, in any order. Each needs id, received_at, draft and comparison."""
    rows = sorted((r for r in rows if r.get("comparison")), key=lambda r: r["id"])
    clean = [r for r in rows if r["comparison"]["clean"]]
    clean_right = sum(agent_was_right(r["comparison"]) for r in clean)
    recent = rows[-BAR_ORDERS:]
    recent_clean = [r for r in recent if r["comparison"]["clean"]]
    recent_wrong = [r["id"] for r in recent_clean if not agent_was_right(r["comparison"])]
    fields = [f for r in rows for f in r["comparison"]["fields"]]
    settled = {r["id"] for r in rows if r["comparison"].get("right") == "agent"}
    fields_right = sum(f["same"] or r["id"] in settled for r in rows for f in r["comparison"]["fields"])
    weeks: dict[str, list[bool]] = {}
    for r in rows:
        year, week, _ = datetime.fromisoformat(r["received_at"]).isocalendar()
        weeks.setdefault(f"{year}-W{week:02d}", []).append(r["comparison"]["clean"])
    missing = []
    if len(rows) < BAR_ORDERS:
        missing.append(f"{BAR_ORDERS - len(rows)} more compared orders")
    if len(recent_clean) < BAR_CLEAN:
        missing.append(f"{BAR_CLEAN - len(recent_clean)} more orders without questions")
    if recent_wrong:
        missing.append(f"no wrong order among the last {BAR_ORDERS}")
    return {"compared": len(rows), "clean": len(clean), "clean_right": clean_right,
            "touchless_rate": len(clean) / len(rows) if rows else None,
            "supported_accuracy": wilson_lower(clean_right, len(clean)) if clean else None,
            "field_accuracy": fields_right / len(fields) if fields else None,
            "wrong_orders": [r["id"] for r in clean if not agent_was_right(r["comparison"])],
            "to_settle": [r["id"] for r in rows if unsettled(r["comparison"])],
            "wrong_fields": Counter(f["field"] for r in rows if r["id"] not in settled for f in r["comparison"]["fields"] if not f["same"]),
            "weeks": [{"week": w, "orders": len(v), "touchless": sum(v)} for w, v in sorted(weeks.items())],
            "bar_met": not missing, "missing": missing}
