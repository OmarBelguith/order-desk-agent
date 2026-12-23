"""Fill an empty Odoo 19 database with the made-up distributor. Run by scripts/odoo_up.sh inside `odoo shell`.

Creates one Odoo user per clerk with Odoo's own sales rights, a read-only group for
the agent, and one API key per user, written to /tmp/erp-keys.json in the container.
"""
# ruff: noqa: F821  (env is provided by odoo shell)
import json
import sys
from datetime import datetime, timedelta

sys.path.insert(0, "/orderdesk")
from orderdesk.demo import catalog  # noqa: E402

env = env(context=dict(env.context, tracking_disable=True, no_reset_password=True, mail_create_nolog=True, lang="en_US",
                       no_vat_validation=True))
company = env.company
company.name = catalog.COMPANY["name"]
env["decimal.precision"].search([("name", "=", "Product Price")]).digits = 4

# the agent's reading account: read access to what the checks need, and nothing it could write
reader_group = env["res.groups"].create({"name": "Order desk reader"})
for model in ("sale.order", "sale.order.line", "res.partner", "product.product", "product.template", "product.pricelist",
              "product.pricelist.item", "stock.quant", "stock.location", "stock.warehouse", "stock.move", "account.move",
              "account.move.line", "res.users"):
    env["ir.model.access"].create({"name": f"order desk reader {model}", "model_id": env["ir.model"]._get_id(model),
                                   "group_id": reader_group.id, "perm_read": True, "perm_write": False, "perm_create": False,
                                   "perm_unlink": False})
# the customer's credit in use is only shown to accounting readers
reader_group.implied_ids = [(4, env.ref("account.group_account_readonly").id)]
# without this feature switched on, Odoo hides every customer's price list
env.ref("base.group_user").implied_ids = [(4, env.ref("product.group_product_pricelist").id), (4, env.ref("uom.group_uom").id)]
groups = {"clerk": "sales_team.group_sale_salesman", "manager": "sales_team.group_sale_manager", "auditor": None}
users, keys = {}, {}
for person in [*catalog.CLERKS, catalog.READER]:
    wanted = [env.ref("base.group_user").id]
    if person["role"] == "reader":
        wanted.append(reader_group.id)
    elif groups[person["role"]]:
        wanted.append(env.ref(groups[person["role"]]).id)
    user = env["res.users"].create({"name": person["name"], "login": person["login"], "email": person["login"],
                                    "group_ids": [(6, 0, wanted)]})
    users[person["login"]] = user
    keys[person["login"]] = env["res.users.apikeys"].with_user(user).sudo()._generate(
        "rpc", "order desk", datetime.now() + timedelta(days=365))

stock = env["stock.warehouse"].search([], limit=1).lot_stock_id
products = {}
for a in catalog.ARTICLES:
    product = env["product.product"].create({
        "name": a["description"], "default_code": a["sku"], "barcode": a["ean"], "list_price": float(a["list_price"]),
        "type": "consu", "is_storable": True, "sale_ok": a["active"], "invoice_policy": "order", "taxes_id": [(5,)],
        "description_sale": False})
    products[a["sku"]] = product
    if a["stock"]:
        env["stock.quant"].create({"product_id": product.id, "location_id": stock.id,
                                   "inventory_quantity": float(a["stock"])}).action_apply_inventory()
piece = env.ref("uom.product_uom_unit")
packs = {}
for a in catalog.ARTICLES:
    links = []
    for label, size in (("VE", a["pack"]), ("Karton", a["carton"])):
        if (label, size) not in packs:
            packs[label, size] = env["uom.uom"].create({"name": f"{label} {size}", "relative_factor": size, "relative_uom_id": piece.id})
        links.append((4, packs[label, size].id))
    products[a["sku"]].product_tmpl_id.uom_ids = links

env["ir.config_parameter"].sudo().set_param("account.use_credit_limit", True)
company.account_use_credit_limit = True
countries = {c.code: c.id for c in env["res.country"].search([("code", "in", ["DE", "FR", "GB"])])}
for c in catalog.CUSTOMERS:
    def place(a):
        return {"street": a["street"], "zip": a["postcode"], "city": a["city"], "country_id": countries[a["country"]]}

    pricelist = env["product.pricelist"].create({
        "name": f"Agreed prices {c['number']}", "currency_id": company.currency_id.id,
        "item_ids": [(0, 0, {"applied_on": "0_product_variant", "product_id": products[s].id,
                             "product_tmpl_id": products[s].product_tmpl_id.id, "compute_price": "fixed",
                             "fixed_price": float(p)}) for s, p in c["agreed"].items()]})
    partner = env["res.partner"].create({
        "name": c["name"], "is_company": True, "ref": c["number"], "vat": c["vat"], "email": f"info@{c['domains'][0]}",
        "user_id": users[c["clerk"]].id, "property_product_pricelist": pricelist.id, "credit_limit": float(c["credit_limit"]),
        **place(c["addresses"][0])})
    for a in c["addresses"]:
        env["res.partner"].create({"name": a["name"], "ref": a["code"], "type": "delivery", "parent_id": partner.id, **place(a)})
    for name in c["contacts"]:
        mailbox = name.lower().replace(" ", ".").replace("ä", "ae").replace("ö", "oe").replace("é", "e")
        env["res.partner"].create({"name": name, "type": "contact", "parent_id": partner.id,
                                   "email": f"{mailbox}@{c['domains'][0]}"})
    past = datetime.now() - timedelta(days=60)
    order = env["sale.order"].create({
        "partner_id": partner.id, "user_id": users[c["clerk"]].id, "client_order_ref": f"ALT-{c['number']}",
        "order_line": [(0, 0, {"product_id": products[s].id, "product_uom_qty": q}) for s, q in c["usual"].items()]})
    order.action_confirm()
    invoice = order._create_invoices()
    invoice.action_post()
    env["account.payment.register"].with_context(active_model="account.move", active_ids=invoice.ids).create({})._create_payments()
    order.picking_ids.action_cancel()
    order.date_order = past
    if c["open_balance"]:
        env["account.move"].create({"move_type": "out_invoice", "partner_id": partner.id, "invoice_line_ids": [
            (0, 0, {"name": "Open invoices", "quantity": 1, "price_unit": float(c["open_balance"]), "tax_ids": [(5,)]})]}).action_post()
env.cr.commit()
with open("/tmp/erp-keys.json", "w") as f:
    json.dump(keys, f, indent=1)
print("seeded", len(products), "articles,", len(catalog.CUSTOMERS), "customers,", len(keys), "users")
