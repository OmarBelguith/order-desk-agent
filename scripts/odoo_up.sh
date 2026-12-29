#!/usr/bin/env bash
# Start a local Odoo 19 with the made-up distributor in it. Keys land in ./erp-keys.json.
set -euo pipefail
cd "$(dirname "$0")/.."
docker compose up -d erp-db
until docker compose exec -T erp-db pg_isready -q -U odoo; do sleep 1; done
odoo() { docker compose run --rm -T --no-deps -v "$PWD:/orderdesk:ro" "$@"; }
# the company's country has to be set before accounting is installed, or it gets a US chart of accounts
odoo erp odoo -d kranich -i base --without-demo=all --stop-after-init
echo 'env.company.write({"country_id": env.ref("base.de").id, "currency_id": env.ref("base.EUR").id}); env.ref("base.EUR").active = True; env.cr.commit()' \
  | odoo erp odoo shell -d kranich --no-http
odoo erp odoo -d kranich -i sale_management,stock,sale_stock,account --without-demo=all --stop-after-init
docker compose up -d erp
docker compose cp orderdesk erp:/orderdesk-src >/dev/null
docker compose exec -T -u root erp sh -c 'mkdir -p /orderdesk && rm -rf /orderdesk/orderdesk && mv /orderdesk-src /orderdesk/orderdesk && chmod -R a+rX /orderdesk'
docker compose exec -T erp odoo shell -d kranich --no-http --db_host erp-db -r odoo -w odoo < scripts/odoo_seed.py
docker compose exec -T erp cat /tmp/erp-keys.json > erp-keys.json
docker compose exec -T erp rm /tmp/erp-keys.json
chmod 600 erp-keys.json
echo "Odoo is at http://localhost:8069"
