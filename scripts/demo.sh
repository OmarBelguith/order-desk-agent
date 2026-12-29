#!/usr/bin/env bash
# The full demo from nothing: Odoo with the made-up distributor, a history of compared orders, and the app.
set -euo pipefail
cd "$(dirname "$0")/.."
export ORDERDESK_ERP=${ORDERDESK_ERP:-odoo} ORDERDESK_DB=${ORDERDESK_DB:-sqlite:///orderdesk.db}
if [ "$ORDERDESK_ERP" = odoo ] && [ ! -f erp-keys.json ]; then scripts/odoo_up.sh; fi
if [ ! -f orderdesk.db ]; then python scripts/demo_history.py; fi
exec uvicorn orderdesk.app:create_app --factory --port "${PORT:-8800}"
