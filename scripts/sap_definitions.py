"""Checks every SAP service, entity set, field, type and link the connector relies on against SAP's own definitions.

SAP publishes them as npm packages under its developer licence, which does not
allow passing them on, so they are downloaded and not kept in this repository:

    mkdir /tmp/sap && cd /tmp/sap
    for s in sales-order sales-order-simulation business-partner product material-stock; do
      npm pack @sap/cloud-sdk-vdm-$s-service@2.1.0; done
    python scripts/sap_definitions.py /tmp/sap
"""

import re
import sys
import tarfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from orderdesk.demo.sap import SERVICES, fields  # noqa: E402


def published(folder: Path) -> dict[tuple[str, str], tuple[dict[str, str], set[str], list[str]]]:
    """(service, entity set) -> fields with types, links, keys."""
    out = {}
    for archive in sorted(folder.glob("*.tgz")):
        with tarfile.open(archive) as tar:
            files = {Path(m.name).name: tar.extractfile(m).read().decode() for m in tar if m.isfile() and m.name.endswith(".js")}
        for name, text in files.items():
            entity = re.search(r"_entityName = '(\w+)'", text)
            if not entity or f"{name[:-3]}Api.js" not in files:
                continue
            api = files[f"{name[:-3]}Api.js"]
            service = re.search(r"_defaultServicePath = '/sap/opu/odata/sap/(\w+)'", text)[1]
            types = dict(re.findall(r"'(\w+)',\s*'(Edm\.\w+)'", api))
            links = set(re.findall(r"'(to_\w+)'", api))
            keys = re.findall(r"'(\w+)'", re.search(r"_keys = \[(.*?)\]", text, re.S)[1])
            out[service, entity[1]] = types, links, keys
    return out


def main() -> int:
    theirs, wrong, checked = published(Path(sys.argv[1])), [], 0
    for service, sets in SERVICES.items():
        for entity, (keys, _, links) in sets.items():
            if (service, entity) not in theirs:
                wrong.append(f"{service}/{entity} is not published")
                continue
            types, their_links, their_keys = theirs[service, entity]
            for name, kind in fields(service, entity).items():
                checked += 1
                if types.get(name) != kind:
                    wrong.append(f"{entity}.{name} is {types.get(name)}, not {kind}")
            wrong += [f"{entity} has no link {name}" for name in links if name not in their_links]
            if sorted(k.partition(":")[0] for k in keys.split()) != sorted(their_keys):
                wrong.append(f"{entity} is identified by {their_keys}")
    print("\n".join(wrong) or f"{checked} fields in {sum(map(len, SERVICES.values()))} entity sets match SAP's definitions.")
    return bool(wrong)


if __name__ == "__main__":
    sys.exit(main())
