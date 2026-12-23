"""Tries the connector on SAP's public sandbox, step by step, and says what works. Reads only, unless told to write.

    SAP_API_KEY=... python scripts/sap_sandbox.py [--write]

The key is free: sign in on https://api.sap.com, open the "Sales Order (A2X)" API and choose "Show API Key".
"""

import argparse
import os
import sys
import uuid
from datetime import date, timedelta
from decimal import Decimal
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from orderdesk.domain import OrderLine, SalesOrder  # noqa: E402
from orderdesk.erp.base import ERPError  # noqa: E402
from orderdesk.erp.sap import SapErps, SapSettings  # noqa: E402


def main() -> int:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--url", default="https://sandbox.api.sap.com/s4hanacloud")
    p.add_argument("--area", nargs=3, default=("1010", "10", "00"), metavar=("ORGANIZATION", "CHANNEL", "DIVISION"))
    p.add_argument("--language", default="EN")
    p.add_argument("--write", action="store_true", help="also try to create one order")
    a = p.parse_args()
    key = os.environ.get("SAP_API_KEY") or sys.exit("Set SAP_API_KEY first.")
    organization, channel, division = a.area
    sap = SapErps(SapSettings(url=a.url, sales_organization=organization, distribution_channel=channel, division=division, language=a.language,
                              headers={"APIKey": key}, users={"sandbox": {"user": "SANDBOX"}})).as_user("sandbox")
    failed = 0

    def step(name, question, show):
        nonlocal failed
        try:
            answer = question()
        except ERPError as exc:
            failed += 1
            print(f"FAILED  {name}: {exc}")
            return None
        except (KeyError, TypeError, ValueError, ArithmeticError) as exc:  # the sandbox answers in a shape the connector does not expect
            failed += 1
            print(f"FAILED  {name}: unexpected answer, {type(exc).__name__}: {exc}")
            return None
        print(f"ok      {name}: {show(answer)}")
        return answer

    customers = step("customers", sap.customers, lambda x: f"{len(x)}, {sum(bool(c.addresses) for c in x)} with a delivery address") or []
    articles = step("articles", sap.articles, lambda x: f"{len(x)}, {sum(a.active for a in x)} on sale") or []
    customer = next((c for c in customers if c.addresses), None)
    past = customer and step("orders", lambda: sap.orders(customer.number, 3650), lambda x: f"{len(x)} for customer {customer.number}")
    known = {x.sku for x in articles if x.active}
    sku = next((line.sku for o in past or [] for line in o.lines if line.sku in known), None) or next(iter(sorted(known)), None)
    if sku:
        step("stock", lambda: sap.stock(sku), lambda x: f"{x} of {sku}")
    if customer and sku:
        price = step("price, by simulating an order", lambda: sap.price(customer.number, sku, Decimal(1)), lambda x: f"{x} for {sku}")
        if price is not None:
            line = OrderLine(sku=sku, quantity=Decimal(1), unit_price=price)
            step("credit check", lambda: sap.credit(customer.number, [line]), lambda x: {True: "passed", False: "stopped", None: "not set up"}[x.passed])
            if a.write:
                origin = f"orderdesk:probe:{uuid.uuid4().hex[:12]}"
                order = SalesOrder(customer_number=customer.number, po_number="PROBE-1", delivery_date=date.today() + timedelta(days=14),
                                   address_code=customer.addresses[0].code, lines=[line])
                step("create an order", lambda: sap.create_order(order, origin), str)
                step("find it again", lambda: sap.find_by_origin(origin), lambda x: x.reference if x else "not there, so this sandbox does not keep what is written")
    return min(failed, 1)


if __name__ == "__main__":
    sys.exit(main())
