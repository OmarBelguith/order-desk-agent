"""The company's rules, in code. The model has no say in any of them."""

from __future__ import annotations

import re
from collections.abc import Callable
from datetime import date, timedelta
from decimal import Decimal

from .domain import Draft, DraftLine, OrderLine, ReadLine, ReadOrder, Severity, StoredOrder
from .erp.base import ERP, Credit, ERPDenied, ERPError, ERPUnavailable
from .intake import Incoming
from .matching import key, match_address, match_article, match_customer, names_site
from .parsing import counted, fold, parse_date, parse_number, parse_price_basis, parse_unit
from .second_reader import Page, unconfirmed, unconfirmed_header

PRICE_TOLERANCE = Decimal("0.005")  # half a percent, and only where the printed price is the agreed one with fewer digits
TERMS = re.compile(r"zahlbar|zahlungs(?:ziel|bedingung|frist)|skonto|rechnung (?:erst|bitte)|vorkasse|payment|payable|\bnet \d+|\d+ days|"
                   r"cash discount|\binvoice (?:in|at|to|after)|reglement|paiement|payable|escompte|fin de mois|virement")
CORRECTS = re.compile(r"\bdoch (?:nicht|nur|lieber|\d)|\bstatt \d|\bnicht \d|korrektur|korrigier|stornier|\bstreich|"
                      r"\binstead\b|\bnot \d|make that|scratch that|(?:should|needs? to|must) be \d|\bcancel|"
                      r"finalement|\bannul|au lieu|plutot|\bpas \d|corrig")
LOOSE_BOX = re.compile(r"box|boite|schachtel|kiste|\bcase")  # words that may mean the pack or the carton
ANY_DATE = re.compile(r"\b20\d\d-\d{1,2}-\d{1,2}\b|\b\d{1,2}\s?[./-]\s?\d{1,2}\s?[./-]\s?(?:20\d\d|\d\d)\b|\b\d{1,2}(?:\.|st|nd|rd|th|er)?\s+(?:of\s+)?[a-z]{3,9}\.?,?\s+20\d\d\b|"
                      r"\b[a-z]{3,9}\.?\s+\d{1,2}(?:st|nd|rd|th)?,?\s+20\d\d\b|"
                      # and without a year
                      r"(?<![\d.,/-])\d{1,2}\.\s?\d{1,2}\.(?!\d)|(?<![\d.,/-])\d\d/\d\d(?![\d/])|"
                      r"\b\d{1,2}(?:\.|st|nd|rd|th|er)?\s+(?:of\s+)?(?:jan|feb|fev|mar|maerz|apr|avr|ma[iy]|jun|juin|jul|juil|aug|aout|sep|o[ck]t|nov|de[cz])[a-z]*")
ACCEPTED = "terms:"  # how payment terms a clerk has accepted for a customer are remembered, next to the article numbers
UNUSUAL_FACTOR = 5  # times the largest quantity this customer has ordered before
DUPLICATE_DAYS = 14
NOTE = Severity.NOTE


def build_draft(read: ReadOrder, incoming: Incoming, erp: ERP, aliases: dict[str, dict[str, str]],
                today: date, waiting: list[StoredOrder] | None = None, origin: str | None = None,
                second: list[Page] | None = None) -> Draft:
    """Match and check one order. Everything a person should see ends up in `flags`.

    `aliases` maps customer number -> the customer's article number -> our article
    number. `waiting` holds orders that are in the order desk but not in the ERP yet.
    """
    draft = Draft()
    if read.kind != "order":
        draft.flag("not_an_order", {"order_change": "This changes an earlier order.", "cancellation": "This cancels an earlier order.",
                                    "quote_request": "This asks for a quote and orders nothing."}.get(
                                        read.kind, "No order was found in this message."))
        if read.kind in {"quote_request", "other"}:
            return draft
    if read.several_orders:
        draft.flag("several_orders", "This message holds more than one order. They have to be split.")

    # who is ordering
    found = match_customer(read, incoming.sender, erp.customers())
    if found.customer is None:
        draft.flag("customer_unknown", f"The hints point to different customers. {found.conflict}." if found.conflict
                   else "No customer on file fits the sender, the name or a number in the document.")
    else:
        customer = found.customer
        draft.customer_number, draft.customer_name, draft.customer_matched_by = customer.number, customer.name, found.matched_by
        domain = incoming.sender.rsplit("@", 1)[-1] if "@" in incoming.sender else ""
        if domain not in customer.domains:
            draft.flag("sender_unknown", f"{incoming.sender or 'The sender'} is not an address {customer.name} has used before.")
        address = match_address(read.delivery_address, customer)
        if address is None:
            draft.flag("address_unknown", "The delivery address is not on file for this customer.")
        else:
            draft.address_code = address.code
            others = [a for a in customer.addresses if a.code != address.code and names_site(incoming.text, a, address)]
            if others and not _states(read.delivery_address):  # nothing was read, so the usual address is only an assumption
                draft.flag("address_unknown", f"The text names {others[0].name}, {others[0].city}. The order goes to {address.city} unless you change it.")

    # order header
    draft.po_number = (read.po_number or "").strip() or None
    if draft.po_number is None:
        draft.flag("po_number_missing", "No order number was found.", severity=NOTE)
    draft.delivery_date = _delivery_date(draft, read.delivery_date, today, None)
    if read.currency and key(read.currency) not in {"eur", "euro", "euros"} and "€" not in read.currency:
        draft.flag("currency", f"The order is in {read.currency}. Prices on file are in EUR.")
    for text in read.special_instructions:
        draft.flag("instruction", f"The customer asks for something the ERP order does not carry: “{text}”")

    # lines
    if not read.lines:
        draft.flag("no_lines", "No order lines were found.")
    articles = erp.articles()
    learned = aliases.get(draft.customer_number or "", {})
    known = {code: sku for code, sku in learned.items() if not code.startswith(ACCEPTED)}
    for i, line in enumerate(read.lines):
        draft.lines.append(_line(draft, i, line, read.decimal_style, articles, known, today))
    dated = [i for i, line in enumerate(draft.lines) if line.delivery_date]
    if dated and len(dated) < len(draft.lines) and not read.delivery_date:
        draft.flag("split_delivery", f"Only {len(dated)} of {len(draft.lines)} lines give a delivery date. "
                   f"The order carries one date, {draft.delivery_date.isoformat()}, for all of them.", dated[0])
    _evidence(draft, read, incoming, articles, known, second)
    seen = "\n".join([incoming.text, *(p.text for p in second or [])])
    _left_over(draft, read, seen, articles, learned, today)
    if draft.customer_number:
        _against_erp(draft, erp, waiting or [], today, origin)
    return draft


def _size_shown(read: ReadLine, style: str, line: DraftLine, article) -> bool:
    """Whether the document itself settles how many pieces are in a box: by saying so, or through a price that only fits one size."""
    if re.search(rf"\b{article.pack}\b", f"{read.unit} {read.description or ''} {read.price_basis or ''}"):
        return True
    price, total = parse_number(read.unit_price, style), parse_number(read.line_total, style)
    return price is not None and (total is not None or parse_unit(read.price_basis) in ("pack", "carton") or not read.price_basis)


def _delivery_date(draft: Draft, text: str | None, today: date, line: int | None) -> date | None:
    if not text:
        return None
    day = parse_date(text, today)
    if day is None:
        if re.search(r"asap|sofort|schnellst|urgent|des que possible|immediate", fold(text)):
            draft.flag("date_asap", f"Wanted as soon as possible (“{text}”).", line, NOTE)
        else:
            draft.flag("date_unreadable", f"“{text}” is not a date I can place.", line)
    elif day < today:
        draft.flag("date_past", f"The delivery date {day.isoformat()} has passed.", line)
    elif day > today + timedelta(days=365):
        draft.flag("date_far", f"The delivery date {day.isoformat()} is more than a year away.", line)
    return day


def _line(draft: Draft, i: int, read: ReadLine, style: str, articles, aliases: dict[str, str], today: date) -> DraftLine:
    line = DraftLine(source=read)
    match = match_article(read, articles, aliases)
    line.candidates = [a.sku for a in match.candidates or []]
    if match.article:
        line.sku, line.article, line.matched_by = match.article.sku, match.article.description, match.matched_by
        if not match.article.active:
            draft.flag("article_discontinued", f"{match.article.sku} is no longer sold.", i)
    if match.conflict:
        draft.flag("article_conflict", match.conflict, i)
    elif match.article is None:
        draft.flag("article_unknown", "No article number on this line is known. "
                   + ("There are suggestions from the description." if line.candidates else "The description fits no article."), i)

    quantity = parse_number(read.quantity, style)
    unit = parse_unit(read.unit)
    if quantity is not None and quantity < 0:
        draft.flag("quantity_unreadable", f"The quantity “{read.quantity}” is negative. Is this a return or a cancellation?", i)
    elif quantity is None or quantity == 0:
        draft.flag("quantity_unreadable", f"The quantity “{read.quantity or ''}” is missing or can be read in two ways.", i)
    elif read.unit and unit is None:
        draft.flag("unit_unknown", f"The unit “{read.unit}” is not known.", i)
    elif match.article or unit not in ("pack", "carton"):  # how much a pack holds depends on the article
        a = match.article
        line.unit_factor = {None: 1, "piece": 1, "pack": a and a.pack, "carton": a and a.carton, "hundred": 100, "thousand": 1000}[unit]
        line.quantity = quantity * line.unit_factor
        if line.quantity != line.quantity.to_integral_value():
            draft.flag("quantity_unreadable", f"{line.quantity} pieces is not a whole number.", i)
        elif a and unit is None and a.pack >= 50 and quantity < a.pack:
            draft.flag("unit_missing", f"{quantity} of what? No unit is given and a pack holds {a.pack}.", i)
        elif a and unit == "pack" and a.carton != a.pack and LOOSE_BOX.search(fold(read.unit)) and not _size_shown(read, style, line, a):
            draft.flag("unit_ambiguous", f"“{read.quantity} {read.unit}”: a pack holds {a.pack}, a carton {a.carton}. "
                       f"I took the pack, {line.quantity:f} pieces.", i)
        elif a and line.quantity % a.pack:
            draft.flag("broken_pack", f"{line.quantity:f} pieces is not a multiple of the pack of {a.pack}.", i, NOTE)

    price = parse_number(read.unit_price, style)
    if read.unit_price and price is None:
        draft.flag("price_unreadable", f"The price “{read.unit_price}” can be read in two ways.", i)
    elif price is not None:
        per = parse_unit(read.price_basis)
        if per in ("pack", "carton"):  # "per box": as many pieces as this article has in a box
            one = re.sub(r"\D", "", read.price_basis) in ("", "1")
            basis = Decimal(match.article.pack if per == "pack" else match.article.carton) if match.article and one else None
        else:  # without a basis, the price is for one of whatever unit was ordered
            basis = parse_price_basis(read.price_basis) if read.price_basis else Decimal(line.unit_factor or 1)
        if basis is None:
            draft.flag("price_unreadable", f"“{read.price_basis}” does not say how many pieces the price covers.", i)
        else:
            line.asked_price = price / basis
            line.price_step = Decimal(1).scaleb(price.as_tuple().exponent) / basis
            total = parse_number(read.line_total, style)
            if total is not None and line.quantity is not None:
                computed = line.quantity * line.asked_price
                if abs(computed - total) > max(Decimal("0.02"), total * PRICE_TOLERANCE):
                    draft.flag("sum_mismatch", f"Quantity times price gives {computed:.2f}, the document says {total:.2f}.", i)
    line.delivery_date = _delivery_date(draft, read.delivery_date, today, i)
    if line.delivery_date and draft.delivery_date and line.delivery_date != draft.delivery_date:
        draft.flag("split_delivery", f"This line has its own delivery date, {line.delivery_date.isoformat()}.", i)
    elif line.delivery_date and not draft.delivery_date:
        draft.delivery_date = line.delivery_date
    return line


def terms_key(text: str) -> str:
    return ACCEPTED + key(text)


def _states(address) -> bool:
    return bool(address and (address.name or address.street or address.postcode or address.city))


def _counted_twice(draft: Draft, text: str, articles) -> None:
    """ "3000 pieces (= 2 cartons)" where two cartons hold 4000: the customer gave two quantities, and only one can be entered."""
    by_sku = {a.sku: a for a in articles}
    codes = [{key(c) for c in (line.source.customer_article, line.source.supplier_article) if c} for line in draft.lines]
    for row in text.splitlines():
        here = [i for i, own in enumerate(codes) if any(c in key(row) for c in own)]
        if len(here) != 1 or not (a := by_sku.get(draft.lines[here[0]].sku)) or draft.lines[here[0]].quantity is None:
            continue
        wanted, unit = draft.lines[here[0]].quantity, parse_unit(draft.lines[here[0]].source.unit)
        pairs = counted(row)
        for number, word, kind in pairs:
            if kind == "piece":
                basis = draft.lines[here[0]].source.price_basis  # "17.90 100 pcs" in a table is a price
                fits = unit not in ("pack", "carton") or number in (wanted, a.pack, a.carton) or number == parse_price_basis(basis)
            else:
                sizes = {a.pack, a.carton} if LOOSE_BOX.search(fold(word)) else {a.pack if kind == "pack" else a.carton}
                fits = wanted in {number * size for size in sizes | {n for n, _, k in pairs if k == "piece" and n != wanted}}
            if not fits:
                draft.flag("quantity_conflict", f"The customer also writes “{number:f} {word}”. A pack holds {a.pack}, a carton {a.carton}, "
                           f"so that is not {wanted:f} pieces.", here[0])


def _left_over(draft: Draft, read: ReadOrder, text: str, articles, learned: dict[str, str], today: date) -> None:
    """What the text says and the prepared order does not carry. Looked for in code, whatever the model made of it."""
    quoted = " ".join(_squash(x) for x in read.special_instructions)
    for sentence in re.split(r"\n|(?<=[.!?;])\s+(?=\D)", text):
        sentence = sentence.strip()
        if TERMS.search(fold(sentence)) and _squash(sentence) not in quoted and terms_key(sentence) not in learned:
            draft.flag("payment_terms", f"The customer names terms the ERP order does not carry: “{sentence}”")
        elif CORRECTS.search(fold(sentence)):
            draft.flag("correction", f"The customer seems to correct the order further on: “{sentence}” Check the lines and quantities against it.")
    _counted_twice(draft, text, articles)
    used = {draft.delivery_date, parse_date(read.order_date)} | {line.delivery_date for line in draft.lines}
    others = sorted({day for found in ANY_DATE.findall(fold(text)) if (day := parse_date(found, today)) and day > today and day not in used})
    if others:
        draft.flag("other_dates", "The text also names " + ", ".join(d.isoformat() for d in others)
                   + ". The order carries one date, so check whether it is meant as several deliveries, and how much goes with each.")


def _squash(text: str) -> str:
    return re.sub(r"\s+", "", fold(text))


def _evidence(draft: Draft, read: ReadOrder, incoming: Incoming, articles, aliases: dict[str, str], second: list[Page] | None = None) -> None:
    """Hold what the model returned against the document itself."""
    source = _squash(incoming.text)

    def absent(value: str | None) -> bool:
        return bool(value) and _squash(value) not in source

    if not incoming.has_images:
        header = {"order number": read.po_number, "delivery date": read.delivery_date}
        for what, value in header.items():
            if absent(value):
                draft.flag("not_in_document", f"The {what} “{value}” does not appear in the document.")
        for i, line in enumerate(read.lines):
            values = {"article number": line.supplier_article or line.customer_article, "quantity": line.quantity,
                      "price": line.unit_price}
            for what, value in values.items():
                if absent(value):
                    draft.flag("not_in_document", f"The {what} “{value}” does not appear in the document.", i)
    # a number we know that stands in the text but on no line: the model skipped something
    listed = {key(n) for line in read.lines for n in (line.supplier_article, line.customer_article, line.ean) if n}
    text = fold(incoming.text)
    if text:
        for number in [a.sku for a in articles] + [a.ean for a in articles if a.ean] + list(aliases):
            k = key(number)
            if len(k) >= 6 and k not in listed and re.search(rf"(?<![a-z0-9]){'[ ./-]?'.join(k)}(?![a-z0-9])", text):
                sku = next((a.sku for a in articles if number in (a.sku, a.ean)), aliases.get(number))
                if sku not in {line.sku for line in draft.lines}:
                    draft.flag("line_missed", f"{number} stands in the document but on no line that was read.")
    total = parse_number(read.order_total, read.decimal_style)
    sums = [parse_number(line.line_total, read.decimal_style) for line in read.lines]
    totals_agree = bool(sums) and None not in sums and total is not None and abs(sum(sums) - total) <= Decimal("0.02")
    if total is not None and sums and None not in sums and not totals_agree:
        # printed totals may include VAT or freight, so only a gap those cannot explain matters
        if not any(abs(sum(sums) * rate - total) <= Decimal("0.05") for rate in (Decimal("1.19"), Decimal("1.20"))):
            draft.flag("total_mismatch", f"The lines add up to {sum(sums):.2f}, the document says {total:.2f}.")
    for what in read.unsure:
        draft.flag("unsure", f"Hard to read: {what}.")
    for i, line in enumerate(read.lines):
        for what in line.unsure:
            draft.flag("unsure", f"Hard to read: {what}.", i)
    if incoming.has_images:
        sums_flagged = any(f.code in {"sum_mismatch", "total_mismatch"} for f in draft.flags)
        if totals_agree and not sums_flagged:
            for what in unconfirmed_header(read, second, incoming.text) if second else []:
                draft.flag("image_unverified", f"The second reader does not confirm {what}, and no sum can prove it.")
            draft.flag("read_from_image", "Read from an image. Every line and the total add up.", severity=NOTE)
        elif second and not sums_flagged and not (doubts := unconfirmed(
                read, second, incoming.text, [a.sku for a in articles] + [a.ean for a in articles if a.ean] + list(aliases))):
            draft.flag("read_twice", "Read from an image by two separate readers. They agree on the order number, the date and every line.",
                       severity=NOTE)
        else:
            draft.flag("image_unverified", "Read from an image, and there are no sums that prove it was read correctly."
                       + (f" The second reader does not confirm {', '.join(doubts)}." if second and not sums_flagged else ""))
    for name in incoming.skipped:
        draft.flag("attachment_skipped", f"An attachment could not be read. {name}")


def _against_erp(draft: Draft, erp: ERP, waiting: list[StoredOrder], today: date, origin: str | None) -> None:
    number = draft.customer_number
    past = [o for o in erp.orders(number) if origin is None or o.origin != origin]
    largest: dict[str, Decimal] = {}
    for order in past:
        for item in order.lines:
            largest[item.sku] = max(largest.get(item.sku, Decimal(0)), item.quantity)

    ordered: dict[str, Decimal] = {}
    for i, line in enumerate(draft.lines):
        if line.sku is None or line.quantity is None:
            continue
        if not any(f.code == "article_discontinued" and f.line == i for f in draft.flags):
            line.agreed_price = _asked(draft, i, erp.price, number, line.sku, line.quantity)
        if line.agreed_price is None:
            pass  # flagged already, and nothing to compare with
        elif line.asked_price is None:
            draft.flag("price_absent", f"No price in the document. The agreed price is {line.agreed_price:.4f}.", i, NOTE)
        elif abs(line.asked_price - line.agreed_price) > min(line.agreed_price * PRICE_TOLERANCE, (line.price_step or 0) / 2):
            draft.flag("price_mismatch", f"The customer writes {line.asked_price:.4f} per piece, "
                       f"the agreed price is {line.agreed_price:.4f}.", i)
        if line.sku in ordered:
            draft.flag("article_twice", f"{line.sku} is on this order more than once.", i)
        ordered[line.sku] = ordered.get(line.sku, Decimal(0)) + line.quantity
        available = erp.stock(line.sku)
        if ordered[line.sku] > available:
            draft.flag("stock_short", f"{ordered[line.sku]:f} ordered, {available:f} in stock.", i)
        if line.sku not in largest:
            draft.flag("first_time", "This customer has not ordered this article before.", i, NOTE)
        elif line.quantity > largest[line.sku] * UNUSUAL_FACTOR:
            draft.flag("quantity_unusual", f"{line.quantity:f} pieces. The most so far was {largest[line.sku]:f}.", i)

    if draft.po_number:
        for order in past + [o for o in waiting if o.customer_number == number]:
            if order.po_number and key(order.po_number) == key(draft.po_number):
                draft.flag("duplicate", f"Order number {draft.po_number} is already entered as {order.reference}.")
                break
    if ordered and not any(f.code == "duplicate" for f in draft.flags):
        cutoff = today - timedelta(days=DUPLICATE_DAYS)
        for order in past + [o for o in waiting if o.customer_number == number]:
            same = {}
            for item in order.lines:
                same[item.sku] = same.get(item.sku, Decimal(0)) + item.quantity
            if same == ordered and (order.created_on or today) >= cutoff:
                draft.flag("duplicate_content", f"{order.reference} has the same articles and quantities and is less than "
                           f"{DUPLICATE_DAYS} days old.")
                break
    priced = [OrderLine(sku=x.sku, quantity=x.quantity, unit_price=x.agreed_price) for x in draft.lines
              if x.sku is not None and x.quantity is not None and x.agreed_price is not None]
    value = sum((x.quantity * x.unit_price for x in priced), Decimal(0))
    limit, used, passed = _asked(draft, None, erp.credit, number, priced) or Credit(None, Decimal(0))
    if passed is False:
        draft.flag("credit_exceeded", f"The ERP's own credit check stops this order of {value:.2f}.")
    elif passed is None and limit is not None and used + value > limit:
        draft.flag("credit_exceeded", f"{used:.2f} open plus {value:.2f} for this order is over the credit limit of {limit:.2f}.")


def _asked[T](draft: Draft, line: int | None, question: Callable[..., T], *about) -> T | None:
    """An ERP can refuse to answer for one article. That is a question for a person, and no reason to drop the whole order."""
    try:
        return question(*about)
    except (ERPDenied, ERPUnavailable):
        raise
    except ERPError as exc:
        draft.flag("erp_refused", str(exc), line)
        return None
