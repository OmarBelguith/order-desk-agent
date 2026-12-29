"""Tries the connector on SAP's public sandbox, step by step, and says what works.

    SAP_API_KEY=... python scripts/sap_sandbox.py

The key is free: sign in on https://api.sap.com, open the "Sales Order (A2X)" API and choose "Show API Key".
The sandbox answers questions and takes no writes. SAP simulates an order through a write, so prices, the
credit check and entering an order cannot be tried there.
"""

import os
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from orderdesk.demo.sap import READ_ONLY, SERVICES, fields  # noqa: E402
from orderdesk.erp.base import ERPError  # noqa: E402
from orderdesk.erp.sap import SapERP, SapErps, SapSettings  # noqa: E402

URL = "https://sandbox.api.sap.com/s4hanacloud"


def definitions(sap: SapERP) -> str:
    """Every field, type, key and link the stand-in knows, and what may be written, against SAP's live definitions."""
    wrong, checked = [], 0
    for service, sets in SERVICES.items():
        text = sap._send("GET", service, "$metadata", headers={"Accept": "application/xml"}).text
        for entity, (keys, _, links) in sets.items():
            found = re.search(rf'<EntityType Name="{entity}Type".*?</EntityType>|<EntityType Name="{entity}".*?</EntityType>', text, re.S)
            if not found:
                wrong.append(f"{entity} does not exist")
                continue
            theirs = {re.search(r'Name="(\w+)"', p)[1]: p for p in re.findall(r"<Property [^>]*>", found[0])}
            for name, kind in fields(service, entity).items():
                checked += 1
                if name not in theirs or f'Type="{kind}"' not in theirs[name]:
                    wrong.append(f"{entity}.{name} is not {kind}")
                elif entity in READ_ONLY and ('sap:creatable="false"' in theirs[name]) != (name in READ_ONLY[entity]):
                    wrong.append(f"{entity}.{name}: what the stand-in lets one write is wrong")
            wrong += [f"{entity} has no link {x}" for x in links if f'<NavigationProperty Name="{x}"' not in found[0]]
            if sorted(re.findall(r'<PropertyRef Name="(\w+)"', found[0])) != sorted(k.partition(":")[0] for k in keys.split()):
                wrong.append(f"{entity} has other keys")
    if wrong:
        raise ERPError("; ".join(wrong))
    return f"{checked} fields as SAP defines them"


def main() -> int:
    key = os.environ.get("SAP_API_KEY") or sys.exit("Set SAP_API_KEY first.")
    sap = SapErps(SapSettings(url=URL, sales_organization="1010", distribution_channel="10", division="00", language="EN",
                              headers={"APIKey": key}, users={"sandbox": {"user": "SANDBOX"}})).as_user("sandbox")
    failed = False

    def step(name, question, show=str):
        nonlocal failed
        try:
            answer = question()
        except (ERPError, KeyError, TypeError, ValueError, ArithmeticError) as exc:
            failed = True
            print(f"FAILED  {name}: {type(exc).__name__}: {exc}")
            return None
        print(f"ok      {name}: {show(answer)}")
        return answer

    step("definitions", lambda: definitions(sap))
    customers = step("customers", sap.customers, lambda x: f"{len(x)}, {sum(bool(c.addresses) for c in x)} with a delivery address") or []
    articles = step("articles", sap.articles, len) or []
    step("orders", lambda: [o for c in customers[:8] for o in sap.orders(c.number, 3650)],
         lambda x: f"{len(x)} of the first 8 customers, {sum(len(o.lines) for o in x)} lines")
    if articles:
        step("stock", lambda: [sap.stock(a.sku) for a in articles[:5]], lambda x: f"{', '.join(map(str, x))} of the first 5 articles")
    step("looking for an order mark", lambda: sap.find_by_origin("orderdesk:none:1"), lambda x: "none found, as it should be" if x is None else x)
    return failed


if __name__ == "__main__":
    sys.exit(main())
