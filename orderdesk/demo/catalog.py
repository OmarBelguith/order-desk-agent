"""The made-up distributor used by the demo, the tests and the evals.

Kranich Industriebedarf GmbH and every customer below are invented. Domains use
the reserved .example ending. The same data fills the in-memory ERP and a real
Odoo database, so both answer the same way.

Prices are per piece in EUR. `agreed` prices override the list price for one
customer. `pack` and `carton` are pieces per pack and per carton.
"""

import re
from decimal import Decimal as D

COMPANY = {"name": "Kranich Industriebedarf GmbH", "country": "DE", "currency": "EUR"}

# sku, description, list price, pack, carton, stock, ean, status
_ARTICLES = """
SK-0933-0830-ZN | Sechskantschraube DIN 933 M8x30 8.8 verzinkt | 0.0920 | 200 | 2000 | 48000 | 4099900001015 | active
SK-0933-0840-ZN | Sechskantschraube DIN 933 M8x40 8.8 verzinkt | 0.1080 | 200 | 2000 | 52000 | 4099900001022 | active
SK-0933-0840-A2 | Sechskantschraube DIN 933 M8x40 Edelstahl A2 | 0.2140 | 100 | 1000 | 18000 | 4099900001039 | active
SK-0933-0850-ZN | Sechskantschraube DIN 933 M8x50 8.8 verzinkt | 0.1260 | 200 | 1600 | 31000 | 4099900001046 | active
SK-0933-1030-ZN | Sechskantschraube DIN 933 M10x30 8.8 verzinkt | 0.1710 | 100 | 1000 | 22000 | 4099900001053 | active
SK-0933-1040-ZN | Sechskantschraube DIN 933 M10x40 8.8 verzinkt | 0.1980 | 100 | 1000 | 26000 | 4099900001060 | active
SK-0933-1040-A2 | Sechskantschraube DIN 933 M10x40 Edelstahl A2 | 0.4120 | 50 | 500 | 9000 | 4099900001077 | active
SK-0933-1260-ZN | Sechskantschraube DIN 933 M12x60 8.8 verzinkt | 0.3890 | 50 | 500 | 7400 | 4099900001084 | active
SK-0912-0616-ZN | Zylinderschraube Innensechskant DIN 912 M6x16 8.8 verzinkt | 0.0740 | 500 | 5000 | 64000 | 4099900001091 | active
SK-0912-0620-ZN | Zylinderschraube Innensechskant DIN 912 M6x20 8.8 verzinkt | 0.0790 | 500 | 5000 | 57000 | 4099900001107 | active
SK-0912-0825-A2 | Zylinderschraube Innensechskant DIN 912 M8x25 Edelstahl A2 | 0.1880 | 200 | 2000 | 15000 | 4099900001114 | active
MU-0934-0600-ZN | Sechskantmutter DIN 934 M6 verzinkt | 0.0180 | 1000 | 10000 | 120000 | 4099900001121 | active
MU-0934-0800-ZN | Sechskantmutter DIN 934 M8 verzinkt | 0.0310 | 500 | 5000 | 98000 | 4099900001138 | active
MU-0934-0800-A2 | Sechskantmutter DIN 934 M8 Edelstahl A2 | 0.0690 | 200 | 2000 | 34000 | 4099900001145 | active
MU-0934-1000-ZN | Sechskantmutter DIN 934 M10 verzinkt | 0.0580 | 200 | 2000 | 61000 | 4099900001152 | active
MU-0985-0800-ZN | Sicherungsmutter DIN 985 M8 verzinkt | 0.0440 | 500 | 5000 | 42000 | 4099900001169 | active
MU-0985-1000-ZN | Sicherungsmutter DIN 985 M10 verzinkt | 0.0790 | 200 | 2000 | 27000 | 4099900001176 | active
SB-0125-0840-ZN | Unterlegscheibe DIN 125 A 8,4 (M8) verzinkt | 0.0120 | 1000 | 10000 | 150000 | 4099900001183 | active
SB-0125-0840-A2 | Unterlegscheibe DIN 125 A 8,4 (M8) Edelstahl A2 | 0.0240 | 500 | 5000 | 70000 | 4099900001190 | active
SB-0125-1050-ZN | Unterlegscheibe DIN 125 A 10,5 (M10) verzinkt | 0.0190 | 500 | 5000 | 88000 | 4099900001206 | active
SB-9021-0840-ZN | Karosseriescheibe DIN 9021 8,4 (M8) verzinkt | 0.0390 | 200 | 2000 | 40000 | 4099900001213 | active
HS-0440-0040-ZN | Holzbauschraube Tellerkopf 4,0x40 TX20 verzinkt | 0.0330 | 500 | 5000 | 45000 | 4099900001220 | active
HS-0450-0060-ZN | Holzbauschraube Tellerkopf 5,0x60 TX25 verzinkt | 0.0610 | 200 | 2000 | 38000 | 4099900001237 | active
HS-0460-0120-ZN | Holzbauschraube Tellerkopf 6,0x120 TX30 verzinkt | 0.1520 | 100 | 800 | 12000 | 4099900001244 | active
DU-0008-0040-NY | Nylonduebel 8x40 mm grau | 0.0420 | 100 | 2000 | 60000 | 4099900001251 | active
DU-0010-0050-NY | Nylonduebel 10x50 mm grau | 0.0650 | 50 | 1000 | 33000 | 4099900001268 | active
AN-0012-0100-ZN | Bolzenanker M12x100 verzinkt | 0.9400 | 25 | 200 | 3200 | 4099900001275 | active
AN-0012-0120-ZN | Bolzenanker M12x120 verzinkt | 1.0800 | 25 | 200 | 2600 | 4099900001282 | active
GW-0976-0810-ZN | Gewindestange DIN 976 M8x1000 verzinkt | 0.8900 | 50 | 50 | 1800 | 4099900001299 | active
GW-0976-1010-ZN | Gewindestange DIN 976 M10x1000 verzinkt | 1.4200 | 25 | 25 | 1500 | 4099900001305 | active
BO-0338-0650-HS | Spiralbohrer HSS-G DIN 338 6,5 mm | 1.3500 | 10 | 100 | 900 | 4099900001312 | active
BO-0338-0850-HS | Spiralbohrer HSS-G DIN 338 8,5 mm | 1.9800 | 10 | 100 | 640 | 4099900001329 | active
TS-0125-0100-IN | Trennscheibe 125x1,0 mm Inox | 0.7900 | 25 | 400 | 8800 | 4099900001336 | active
TS-0230-0190-IN | Trennscheibe 230x1,9 mm Inox | 1.6400 | 25 | 200 | 2100 | 4099900001343 | active
KB-0200-0036-SW | Kabelbinder 200x3,6 mm schwarz | 0.0210 | 100 | 10000 | 90000 | 4099900001350 | active
KB-0300-0048-SW | Kabelbinder 300x4,8 mm schwarz | 0.0440 | 100 | 5000 | 52000 | 4099900001367 | active
HA-0003-0009-NI | Arbeitshandschuh Nitril Gr. 9 (Paar) | 1.9500 | 12 | 144 | 1500 | 4099900001374 | active
HA-0003-0010-NI | Arbeitshandschuh Nitril Gr. 10 (Paar) | 1.9500 | 12 | 144 | 1320 | 4099900001381 | active
SI-0310-0001-TR | Silikon transparent Kartusche 310 ml | 3.4900 | 12 | 240 | 420 | 4099900001398 | active
SP-0400-0001-SM | Schmierspray Mehrzweck Dose 400 ml | 2.8500 | 12 | 144 | 36 | 4099900001404 | active
SK-0931-1080-ZN | Sechskantschraube DIN 931 M10x80 8.8 verzinkt | 0.3120 | 100 | 600 | 0 | 4099900001411 | discontinued
"""

ARTICLES = []
for _row in _ARTICLES.strip().splitlines():
    sku, desc, price, pack, carton, stock, ean, status = (c.strip() for c in _row.split("|"))
    ARTICLES.append({"sku": sku, "description": desc, "list_price": D(price), "pack": int(pack),
                     "carton": int(carton), "stock": D(stock), "ean": ean, "active": status == "active"})

_WORDS = {  # German, English, French
    "Sechskantschraube": ("Hex bolt", "Vis à tête hexagonale"), "Zylinderschraube Innensechskant": ("Socket head cap screw", "Vis à six pans creux"),
    "Sechskantmutter": ("Hex nut", "Écrou hexagonal"), "Sicherungsmutter": ("Lock nut", "Écrou frein"),
    "Unterlegscheibe": ("Flat washer", "Rondelle plate"), "Karosseriescheibe": ("Fender washer", "Rondelle large"),
    "Holzbauschraube Tellerkopf": ("Timber screw, washer head", "Vis à bois tête disque"), "Nylonduebel": ("Nylon wall plug", "Cheville nylon"),
    "Bolzenanker": ("Wedge anchor", "Goujon d'ancrage"), "Gewindestange": ("Threaded rod", "Tige filetée"), "Spiralbohrer": ("Twist drill", "Foret"),
    "Trennscheibe": ("Cutting disc", "Disque à tronçonner"), "Kabelbinder": ("Cable tie", "Collier de câblage"),
    "Arbeitshandschuh Nitril Gr.": ("Nitrile work glove, size", "Gant de travail nitrile, taille"), "(Paar)": ("(pair)", "(paire)"),
    "Silikon transparent Kartusche": ("Clear silicone, cartridge", "Silicone transparent, cartouche"),
    "Schmierspray Mehrzweck Dose": ("Multi-purpose lubricant, spray can", "Lubrifiant multi-usage, aérosol"),
    "Edelstahl": ("stainless steel", "inox"), "verzinkt": ("zinc plated", "zingué"), "grau": ("grey", "gris"), "schwarz": ("black", "noir"),
}


def described(description: str, lang: str) -> str:
    """An article's description in English or French, for orders from abroad and for the public demo."""
    if lang == "de":
        return description
    for german, others in _WORDS.items():
        description = description.replace(german, others[lang == "fr"])
    return re.sub(r"(\d),(\d)", r"\1.\2", description) if lang == "en" else description


CLERKS = [
    {"login": "jonas@kranich.example", "name": "Jonas Reuter", "role": "clerk"},
    {"login": "mara@kranich.example", "name": "Mara Lindqvist", "role": "clerk"},
    {"login": "petra@kranich.example", "name": "Petra Holm", "role": "manager"},
    {"login": "audit@kranich.example", "name": "Yannick Orth", "role": "auditor"},
]

# opens the master data for the agent; may read and never write
READER = {"login": "orderdesk-reader@kranich.example", "name": "Order desk (read only)", "role": "reader"}


def _addr(code, name, street, postcode, city, country):
    return {"code": code, "name": name, "street": street, "postcode": postcode, "city": city, "country": country}


# agreed: price per piece; aliases: the customer's own article number -> our sku;
# usual: the largest quantity (pieces) this customer ordered of an article so far
CUSTOMERS = [
    {"number": "10014", "name": "Windhof Metallbau GmbH", "vat": "DE811900014", "domains": ["windhof-metallbau.example"],
     "clerk": "jonas@kranich.example", "credit_limit": D(15000), "open_balance": D("4210.50"),
     "contacts": ["Sabine Trautmann", "Uwe Kessler"],
     "addresses": [_addr("10014-1", "Windhof Metallbau GmbH", "Gewerbestraße 18", "21079", "Hamburg", "DE"),
                   _addr("10014-2", "Windhof Metallbau GmbH, Werk 2", "Am Alten Gleis 5", "21217", "Seevetal", "DE")],
     "agreed": {"SK-0933-0840-ZN": D("0.0990"), "SK-0933-1040-ZN": D("0.1820"), "MU-0934-0800-ZN": D("0.0280"),
                "SB-0125-0840-ZN": D("0.0105"), "SK-0933-0840-A2": D("0.1980")},
     "aliases": {"WM-4711": "SK-0933-0840-ZN", "WM-4712": "SK-0933-1040-ZN", "WM-4720": "MU-0934-0800-ZN",
                 "WM-4731": "SB-0125-0840-ZN"},
     "usual": {"SK-0933-0840-ZN": 6000, "SK-0933-1040-ZN": 3000, "MU-0934-0800-ZN": 10000, "SB-0125-0840-ZN": 10000,
               "SK-0933-0840-A2": 2000, "AN-0012-0100-ZN": 200}},
    {"number": "10027", "name": "Käfer & Sohn Maschinenbau KG", "vat": "DE811900027", "domains": ["kaefer-maschinenbau.example"],
     "clerk": "jonas@kranich.example", "credit_limit": D(40000), "open_balance": D("11880.00"),
     "contacts": ["Dieter Käfer", "Nadine Vollmer"],
     "addresses": [_addr("10027-1", "Käfer & Sohn Maschinenbau KG", "Industriering 44", "38112", "Braunschweig", "DE")],
     "agreed": {"SK-0912-0616-ZN": D("0.0660"), "SK-0912-0620-ZN": D("0.0710"), "SK-0912-0825-A2": D("0.1690"),
                "BO-0338-0650-HS": D("1.1900"), "BO-0338-0850-HS": D("1.7500")},
     "aliases": {"100-2231": "SK-0912-0616-ZN", "100-2232": "SK-0912-0620-ZN", "100-2290": "SK-0912-0825-A2",
                 "300-0065": "BO-0338-0650-HS", "300-0085": "BO-0338-0850-HS"},
     "usual": {"SK-0912-0616-ZN": 15000, "SK-0912-0620-ZN": 15000, "SK-0912-0825-A2": 4000, "BO-0338-0650-HS": 50,
               "BO-0338-0850-HS": 50}},
    {"number": "10033", "name": "Solarmontage Nordwind GmbH", "vat": "DE811900033", "domains": ["nordwind-solar.example"],
     "clerk": "mara@kranich.example", "credit_limit": D(8000), "open_balance": D("7350.00"),
     "contacts": ["Björn Hansen"],
     "addresses": [_addr("10033-1", "Solarmontage Nordwind GmbH", "Deichweg 3", "25813", "Husum", "DE"),
                   _addr("10033-2", "Solarmontage Nordwind GmbH, Lager Heide", "Bahnhofstraße 71", "25746", "Heide", "DE")],
     "agreed": {"SK-0933-0840-A2": D("0.1890"), "MU-0934-0800-A2": D("0.0610"), "SB-0125-0840-A2": D("0.0210")},
     "aliases": {}, "usual": {"SK-0933-0840-A2": 5000, "MU-0934-0800-A2": 6000, "SB-0125-0840-A2": 10000,
                              "KB-0300-0048-SW": 5000}},
    {"number": "10041", "name": "Schreinerei Ostermann e.K.", "vat": "DE811900041", "domains": ["schreinerei-ostermann.example"],
     "clerk": "mara@kranich.example", "credit_limit": D(3000), "open_balance": D("0"),
     "contacts": ["Hilde Ostermann"],
     "addresses": [_addr("10041-1", "Schreinerei Ostermann e.K.", "Lindenallee 9", "48149", "Münster", "DE")],
     "agreed": {}, "aliases": {}, "usual": {"HS-0440-0040-ZN": 2000, "HS-0450-0060-ZN": 2000, "HS-0460-0120-ZN": 400,
                                            "SI-0310-0001-TR": 24, "DU-0008-0040-NY": 500}},
    {"number": "10058", "name": "Elektro Priemer GmbH", "vat": "DE811900058", "domains": ["elektro-priemer.example"],
     "clerk": "mara@kranich.example", "credit_limit": D(6000), "open_balance": D("910.20"),
     "contacts": ["Tarek Aydin", "Lena Priemer"],
     "addresses": [_addr("10058-1", "Elektro Priemer GmbH", "Werkstraße 2", "04229", "Leipzig", "DE"),
                   _addr("10058-2", "Elektro Priemer GmbH, Baustelle Halle", "Messeplatz 1", "06116", "Halle (Saale)", "DE")],
     "agreed": {"KB-0200-0036-SW": D("0.0180"), "KB-0300-0048-SW": D("0.0390"), "DU-0008-0040-NY": D("0.0380")},
     "aliases": {"EP100200": "KB-0200-0036-SW", "EP100300": "KB-0300-0048-SW", "EP200840": "DU-0008-0040-NY"},
     "usual": {"KB-0200-0036-SW": 10000, "KB-0300-0048-SW": 5000, "DU-0008-0040-NY": 4000, "DU-0010-0050-NY": 1000}},
    {"number": "20011", "name": "Menuiserie Valcourt SAS", "vat": "FR40819000011", "domains": ["valcourt-menuiserie.example"],
     "clerk": "mara@kranich.example", "credit_limit": D(12000), "open_balance": D("2400.00"),
     "contacts": ["Élodie Marchand"],
     "addresses": [_addr("20011-1", "Menuiserie Valcourt SAS", "14 rue des Tilleuls", "67000", "Strasbourg", "FR"),
                   _addr("20011-2", "Menuiserie Valcourt SAS, Atelier Sud", "3 chemin du Moulin", "68100", "Mulhouse", "FR")],
     "agreed": {"HS-0450-0060-ZN": D("0.0560"), "HS-0460-0120-ZN": D("0.1410")},
     "aliases": {"VIS-5060": "HS-0450-0060-ZN", "VIS-6120": "HS-0460-0120-ZN", "SIL-TR": "SI-0310-0001-TR"},
     "usual": {"HS-0450-0060-ZN": 4000, "HS-0460-0120-ZN": 1600, "SI-0310-0001-TR": 48, "HS-0440-0040-ZN": 5000}},
    {"number": "20024", "name": "Atelier Brunet SARL", "vat": "FR40819000024", "domains": ["atelier-brunet.example"],
     "clerk": "jonas@kranich.example", "credit_limit": D(5000), "open_balance": D("300.00"),
     "contacts": ["Marc Brunet"],
     "addresses": [_addr("20024-1", "Atelier Brunet SARL", "27 avenue de la Gare", "57000", "Metz", "FR")],
     "agreed": {}, "aliases": {}, "usual": {"TS-0125-0100-IN": 400, "TS-0230-0190-IN": 100, "HA-0003-0009-NI": 48,
                                            "HA-0003-0010-NI": 48, "SK-0933-0830-ZN": 2000}},
    {"number": "30012", "name": "Thornbury Joinery Ltd", "vat": "GB819000012", "domains": ["thornbury-joinery.example"],
     "clerk": "jonas@kranich.example", "credit_limit": D(10000), "open_balance": D("1520.00"),
     "contacts": ["Imogen Clarke"],
     "addresses": [_addr("30012-1", "Thornbury Joinery Ltd", "Unit 6, Mill Lane", "BS35 2AA", "Bristol", "GB")],
     "agreed": {"HS-0450-0060-ZN": D("0.0570"), "HS-0440-0040-ZN": D("0.0300")},
     "aliases": {"TJ-WS-560": "HS-0450-0060-ZN", "TJ-WS-440": "HS-0440-0040-ZN"},
     "usual": {"HS-0450-0060-ZN": 6000, "HS-0440-0040-ZN": 10000, "HS-0460-0120-ZN": 800, "TS-0125-0100-IN": 100}},
    {"number": "30025", "name": "Harrow Fabrications Ltd", "vat": "GB819000025", "domains": ["harrow-fab.example"],
     "clerk": "jonas@kranich.example", "credit_limit": D(20000), "open_balance": D("6100.00"),
     "contacts": ["Gareth Pugh", "Priya Nair"],
     "addresses": [_addr("30025-1", "Harrow Fabrications Ltd", "41 Forge Road", "S9 2EX", "Sheffield", "GB"),
                   _addr("30025-2", "Harrow Fabrications Ltd, Yard B", "8 Canal Street", "S4 7YQ", "Sheffield", "GB")],
     "agreed": {"SK-0933-1040-ZN": D("0.1790"), "MU-0934-1000-ZN": D("0.0520"), "SB-0125-1050-ZN": D("0.0170"),
                "SK-0933-1260-ZN": D("0.3600")},
     "aliases": {"HF10040": "SK-0933-1040-ZN", "HF10N": "MU-0934-1000-ZN", "HF10W": "SB-0125-1050-ZN",
                 "HF12060": "SK-0933-1260-ZN"},
     "usual": {"SK-0933-1040-ZN": 5000, "MU-0934-1000-ZN": 6000, "SB-0125-1050-ZN": 10000, "SK-0933-1260-ZN": 1000,
               "TS-0125-0100-IN": 800, "GW-0976-1010-ZN": 100}},
]
