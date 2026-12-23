"""Draw an order as the kind of document a customer would send."""

from __future__ import annotations

import csv
import io
import random
from datetime import date
from decimal import Decimal
from email.message import EmailMessage

import openpyxl
import pypdfium2 as pdfium
from PIL import Image, ImageFilter
from reportlab.lib.pagesizes import A4
from reportlab.lib.units import mm
from reportlab.pdfgen.canvas import Canvas

WORDS = {
    "de": {"title": "Bestellung", "no": "Bestellnummer", "date": "Datum", "due": "Liefertermin", "to": "Lieferadresse", "pos": "Pos.",
           "ours": "Ihre Art.-Nr.", "theirs": "Unsere Art.-Nr.", "desc": "Bezeichnung", "qty": "Menge", "unit": "Einheit",
           "price": "Preis EUR", "per": "je", "sum": "Betrag EUR", "total": "Gesamt netto EUR", "custno": "Unsere Kundennummer bei Ihnen",
           "piece": "Stk", "pack": "VE", "carton": "Karton", "supplier": "Lieferant"},
    "en": {"title": "Purchase Order", "no": "PO number", "date": "Date", "due": "Delivery date", "to": "Deliver to", "pos": "Line",
           "ours": "Your part no.", "theirs": "Our part no.", "desc": "Description", "qty": "Qty", "unit": "Unit", "price": "Price EUR",
           "per": "per", "sum": "Amount EUR", "total": "Net total EUR", "custno": "Our account number with you", "piece": "pcs",
           "pack": "box", "carton": "carton", "supplier": "Supplier"},
    "fr": {"title": "Bon de commande", "no": "N° de commande", "date": "Date", "due": "Date de livraison", "to": "Adresse de livraison",
           "pos": "Pos.", "ours": "Votre réf.", "theirs": "Notre réf.", "desc": "Désignation", "qty": "Quantité", "unit": "Unité",
           "price": "Prix EUR", "per": "par", "sum": "Montant EUR", "total": "Total HT EUR", "custno": "Notre n° client chez vous",
           "piece": "pièces", "pack": "boîte", "carton": "carton", "supplier": "Fournisseur"},
}


def number(value: Decimal, lang: str, places: int | None = None) -> str:
    if places is None:
        text = f"{value.normalize():,f}"
    else:
        text = f"{value:,.{places}f}"
    if lang == "en":
        return text
    group = " " if lang == "fr" else "."
    return text.replace(",", "§").replace(".", ",").replace("§", group)


def day(value: date, lang: str) -> str:
    return value.strftime("%d/%m/%Y") if lang in ("fr", "en") else value.strftime("%d.%m.%Y")


def table(spec: dict) -> tuple[list[str], list[list[str]], Decimal]:
    """Header cells, rows and the net total, in the customer's own number style."""
    w, lang = WORDS[spec["lang"]], spec["lang"]
    columns = spec["columns"]
    rows, total = [], Decimal(0)
    for i, x in enumerate(spec["lines"], 1):
        pieces = x["quantity"] * x["factor"]
        amount = (pieces * x["price"]).quantize(Decimal("0.01"))
        total += amount
        basis = spec.get("basis", 1)
        shown = x["price"] * (x["factor"] if basis == "unit" else basis)
        cells = {"pos": str(i * spec.get("pos_step", 1)), "ours": x.get("sku_shown", ""), "theirs": x.get("code", ""), "ean": x.get("ean", ""),
                 "desc": x["description"], "qty": number(Decimal(x["quantity"]), lang), "unit": w[x["unit"]],
                 "price": number(shown, lang, 2 if basis in (100, 1000, "unit") else 4),
                 "per": f"{basis} {w['piece']}" if basis != "unit" else w[x["unit"]], "sum": number(amount, lang, 2)}
        rows.append([cells[c] for c in columns])
    return [w.get(c, "EAN") for c in columns], rows, total


def pdf(spec: dict) -> bytes:
    w, lang = WORDS[spec["lang"]], spec["lang"]
    out = io.BytesIO()
    c = Canvas(out, pagesize=A4, invariant=1)
    width, height = A4
    layout = spec.get("layout", 0)
    x0 = 18 * mm
    y = height - 20 * mm
    c.setFont("Helvetica-Bold", 13)
    if layout == 1:
        c.drawRightString(width - x0, y, spec["customer"])
    else:
        c.drawString(x0, y, spec["customer"])
    c.setFont("Helvetica", 8)
    c.drawString(x0, y - 5 * mm, spec["customer_address"])
    y -= 18 * mm
    c.setFont("Helvetica", 9)
    c.drawString(x0, y, f"{w['supplier']}: Kranich Industriebedarf GmbH")
    y -= 10 * mm
    c.setFont("Helvetica-Bold", 15)
    c.drawString(x0, y, w["title"])
    y -= 8 * mm
    c.setFont("Helvetica", 9)
    head = [(w["no"], spec["po"]), (w["date"], day(spec["date"], lang))]
    if spec.get("due_shown"):
        head.append((w["due"], spec["due_shown"]))
    if spec.get("custno"):
        head.append((w["custno"], spec["custno"]))
    if spec.get("contact"):
        head.append(({"de": "Ansprechpartner", "en": "Contact", "fr": "Interlocuteur"}[lang], spec["contact"]))
    if spec.get("ship_to"):
        head.append((w["to"], spec["ship_to"]))
    for i, (label, value) in enumerate(head):
        if layout == 2 and i % 2:
            c.drawString(width / 2, y + 5 * mm, f"{label}: {value}")
            continue
        c.drawString(x0, y, f"{label}: {value}")
        y -= 5 * mm
    y -= 6 * mm
    header, rows, total = table(spec)
    share = {"pos": 9, "ours": 34, "theirs": 24, "ean": 27, "desc": 58, "qty": 16, "unit": 15, "price": 18, "per": 16, "sum": 20}
    used = [share[k] for k in spec["columns"]]
    scale = (width - 2 * x0) / (sum(used) * mm)
    size = 7.5 if scale > 0.95 else 6.4
    edges, x = [], x0
    for u in used:
        edges.append((x, u * mm * scale))
        x += u * mm * scale

    def row(cells, font):
        nonlocal y
        c.setFont(font, size)
        lines = 1
        for (left, wide), text, column in zip(edges, cells, spec["columns"]):
            if column in ("qty", "price", "sum"):
                c.drawRightString(left + wide - 2 * mm, y, text)
                continue
            parts, current = [], ""
            for word in text.split():
                if current and c.stringWidth(f"{current} {word}", font, size) > wide - 1.5 * mm:
                    parts.append(current)
                    current = word
                else:
                    current = f"{current} {word}".strip()
            parts.append(current)
            for k, part in enumerate(parts):
                c.drawString(left, y - k * 3.2 * mm, part)
            lines = max(lines, len(parts))
        y -= lines * 3.2 * mm + 2.6 * mm

    row(header, "Helvetica-Bold")
    c.line(x0, y + 3.4 * mm, width - x0, y + 3.4 * mm)
    y -= 1 * mm
    for cells in rows:
        row(cells, "Helvetica")
    if "sum" in spec["columns"]:
        y -= 2 * mm
        c.setFont("Helvetica-Bold", 9)
        c.drawRightString(width - x0, y, f"{w['total']}: {number(total, lang, 2)}")
        y -= 8 * mm
    c.setFont("Helvetica", 8.5)
    for text in spec.get("notes", []):
        y -= 5 * mm
        c.drawString(x0, y, text)
    c.save()
    return out.getvalue()


def scan(document: bytes, seed: int, damage: float = 1.0, quality: int = 60) -> bytes:
    """The same page, printed and put on an office scanner: slightly turned, grey and speckled."""
    rng = random.Random(seed)
    page = pdfium.PdfDocument(document)[0].render(scale=150 / 72).to_pil().convert("L")
    page = page.rotate(rng.uniform(-1.3, 1.3) * damage, expand=False, fillcolor=250, resample=Image.BICUBIC)
    page = page.filter(ImageFilter.GaussianBlur(0.55 * damage))
    noise = Image.frombytes("L", page.size, rng.randbytes(page.width * page.height))
    page = Image.blend(page, noise, 0.07 * damage)
    out = io.BytesIO()
    page.save(out, "PDF", resolution=150, quality=quality, creationDate="D:20270104", modDate="D:20270104")
    return out.getvalue()


def photo(document: bytes, seed: int) -> bytes:
    rng = random.Random(seed)
    page = pdfium.PdfDocument(document)[0].render(scale=170 / 72).to_pil().convert("RGB")
    page = page.crop((0, 0, page.width, int(page.height * 0.62)))
    page = page.rotate(rng.uniform(-3, 3), expand=True, fillcolor=(92, 78, 66), resample=Image.BICUBIC)
    shade = Image.linear_gradient("L").resize(page.size).rotate(180).point(lambda v: 150 + v * 105 // 255)
    page = Image.composite(page, Image.new("RGB", page.size, (40, 34, 30)), shade)
    out = io.BytesIO()
    page.save(out, "JPEG", quality=62)
    return out.getvalue()


def xlsx(spec: dict) -> bytes:
    w = WORDS[spec["lang"]]
    book = openpyxl.Workbook()
    book.properties.created = book.properties.modified = spec["stamp"]
    sheet = book.active
    sheet.title = w["title"][:30]
    sheet.append([spec["customer"]])
    sheet.append([w["no"], spec["po"]])
    if spec.get("due"):
        sheet.append([w["due"], spec["due"]])
    if spec.get("ship_to"):
        sheet.append([w["to"], spec["ship_to"]])
    sheet.append([])
    sheet.append([w.get(k, "EAN") for k in spec["columns"]])
    for i, x in enumerate(spec["lines"], 1):
        basis = spec.get("basis", 1)
        cells = {"pos": i, "ours": x.get("sku_shown"), "theirs": x.get("code"), "ean": x.get("ean"), "desc": x["description"],
                 "qty": x["quantity"], "unit": w[x["unit"]], "price": float(x["price"] * (x["factor"] if basis == "unit" else basis)),
                 "per": basis if basis != "unit" else w[x["unit"]],
                 "sum": float((x["quantity"] * x["factor"] * x["price"]).quantize(Decimal("0.01")))}
        sheet.append([cells[k] for k in spec["columns"]])
    out = io.BytesIO()
    book.save(out)
    return out.getvalue()


def csv_file(spec: dict) -> bytes:
    header, rows, _ = table(spec)
    out = io.StringIO()
    writer = csv.writer(out, delimiter=";")
    writer.writerow(header)
    writer.writerows(rows)
    return out.getvalue().encode("cp1252")


def eml(sender: str, subject: str, body: str, case_id: str, attachments: list[tuple[str, bytes]] = (), html: str | None = None) -> bytes:
    msg = EmailMessage()
    msg["From"] = sender
    msg["To"] = "bestellung@kranich.example"
    msg["Subject"] = subject
    msg["Date"] = "Mon, 04 Jan 2027 08:12:00 +0100"
    msg["Message-ID"] = f"<{case_id}@{sender.rsplit('@', 1)[-1].rstrip('>')}>"
    msg.set_content(html if html else body, subtype="html" if html else "plain")
    kinds = {"pdf": ("application", "pdf"), "jpg": ("image", "jpeg"), "csv": ("text", "csv"),
             "xlsx": ("application", "vnd.openxmlformats-officedocument.spreadsheetml.sheet")}
    for name, content in attachments:
        main, sub = kinds[name.rsplit(".", 1)[-1]]
        msg.add_attachment(content, maintype=main, subtype=sub, filename=name)
    if attachments:
        msg.set_boundary(f"=={case_id}==")
    return msg.as_bytes()
