"""Turn text copied from a document into numbers, dates and units.

The model copies, this file computes. A wrong decimal point is the most
expensive mistake an order desk can make, so it never depends on a model.
"""

from __future__ import annotations

import re
from datetime import date, timedelta
from decimal import Decimal, InvalidOperation

_NUMBER = re.compile(r"\d[\d.,'\u00a0\u202f ]*")
_MINUS = re.compile(r"(?:^|\s)[-\u2212\u2013]\s?\d|\d[-\u2212\u2013]\s*$")  # "-200", and "200-" as SAP prints it. "10,-" is a price without cents


def parse_number(text: str | None, style: str = "unknown") -> Decimal | None:
    """Read a printed number. Returns None when it can be read in two ways.

    "1.000" is one thousand in a German document and one in an English one, so
    without a known style it is ambiguous. "1.234,50" is not. A minus stays: a return must not become an order.
    """
    if text is None:
        return None
    found = _NUMBER.findall(text)
    if len(found) != 1:
        return None
    raw = re.sub(r"['\u00a0\u202f ]", "", found[0]).rstrip(".,")
    dots, commas = raw.count("."), raw.count(",")
    if dots and commas:
        decimal = "," if raw.rfind(",") > raw.rfind(".") else "."
        if raw.count(decimal) > 1:
            return None
    elif dots or commas:
        mark = "." if dots else ","
        count = dots or commas
        tail = len(raw) - raw.rfind(mark) - 1
        if count > 1:
            decimal = "," if mark == "." else "."  # a repeated mark can only group thousands
        elif tail != 3 or raw.startswith("0"):
            decimal = mark
        elif style == "comma":
            decimal = ","
        elif style == "point":
            decimal = "."
        else:
            return None
    else:
        decimal = "."
    group = "." if decimal == "," else ","
    if group in raw:
        whole = raw.split(decimal)[0]
        if not re.fullmatch(rf"\d{{1,3}}(?:{re.escape(group)}\d{{3}})+", whole):
            return None
    try:
        number = Decimal(raw.replace(group, "").replace(decimal, "."))
        return -number if _MINUS.search(text) else number
    except InvalidOperation:
        return None


_MONTHS = {
    1: "januar jan january janvier janv", 2: "februar feb february fevrier fevr", 3: "maerz mar mrz march mars",
    4: "april apr avril avr", 5: "mai may", 6: "juni jun june juin", 7: "juli jul july juillet juil",
    8: "august aug aout", 9: "september sep sept septembre", 10: "oktober okt october oct octobre",
    11: "november nov novembre", 12: "dezember dez december dec decembre",
}
_MONTH_BY_NAME = {name: number for number, names in _MONTHS.items() for name in names.split()}


def fold(text: str) -> str:
    """Lower case without accents, with German umlauts written out."""
    text = text.lower().translate(str.maketrans({"ä": "ae", "ö": "oe", "ü": "ue", "ß": "ss", "é": "e", "è": "e",
                                                  "ê": "e", "û": "u", "ù": "u", "à": "a", "â": "a", "î": "i",
                                                  "ï": "i", "ô": "o", "ç": "c", "œ": "oe"}))
    return text


_WEEKDAYS = ("montag monday lundi", "dienstag tuesday mardi", "mittwoch wednesday mercredi", "donnerstag thursday jeudi",
             "freitag friday vendredi", "samstag sonnabend saturday samedi", "sonntag sunday dimanche")
NEAR = timedelta(days=180)  # a date without a year is the next one to come, unless that is so far off that a past one may be meant


def parse_date(text: str | None, today: date | None = None) -> date | None:
    """Read a printed date. Calendar weeks resolve to their Friday, the last working day.

    With `today`, a date printed without a year is read as the next one to come. A weekday that does not fit the date makes it unreadable.
    """
    if not text:
        return None
    t = fold(text)
    day = _full_date(t) or (today and _next_date(t, today)) or None
    named = {i for i, names in enumerate(_WEEKDAYS) if set(names.split()) & set(re.findall(r"[a-z]+", t))}
    return None if day and named and day.weekday() not in named else day


def _next_date(t: str, today: date) -> date | None:
    if re.search(r"\b(?:19|20)\d\d\b", t):
        return None  # a year is there, and the full reading has already refused it
    if m := re.search(r"\b(?:kw|cw|week|semaine|sem\.?)\s*(\d{1,2})\b", t):
        days = [_week(year, m[1]) for year in (today.year, today.year + 1)]
    elif m := re.search(r"(?<![\d.,/-])(\d{1,2})\s?[./]\s?(\d{1,2})(?![\d,/-]|\.\d)", t):
        days = [_date(year, m[2], m[1]) for year in (today.year, today.year + 1)]
    elif m := re.search(r"\b(\d{1,2})(?:\.|st|nd|rd|th|er)?\s+(?:of\s+)?([a-z]+)\b", t):
        days = [_date(year, _MONTH_BY_NAME.get(m[2]), m[1]) for year in (today.year, today.year + 1)]
    elif m := re.search(r"\b([a-z]+)\.?\s+(\d{1,2})(?:st|nd|rd|th)?\b", t):
        days = [_date(year, _MONTH_BY_NAME.get(m[1]), m[2]) for year in (today.year, today.year + 1)]
    else:
        return None
    return next((day for day in days if day and today <= day <= today + NEAR), None)


def _week(year: int, week: str) -> date | None:
    try:
        return date.fromisocalendar(year, int(week), 5)
    except ValueError:
        return None


def _full_date(t: str) -> date | None:
    if m := re.search(r"\b(20\d\d)-(\d{1,2})-(\d{1,2})\b", t):
        return _date(m[1], m[2], m[3])
    if m := re.search(r"\b(?:kw|cw|week|semaine|sem\.?)\s*(\d{1,2})\s*(?:[/.\-]\s*|\s+(?:in\s+)?)(20\d\d)\b", t):
        try:
            return date.fromisocalendar(int(m[2]), int(m[1]), 5)
        except ValueError:
            return None
    if m := re.search(r"\b(\d{1,2})\s*[./-]\s*(\d{1,2})\s*[./-]\s*(20\d\d|\d\d)\b", t):
        return _date(m[3], m[2], m[1])  # day first: every customer in scope is European
    if m := re.search(r"\b(\d{1,2})(?:\.|st|nd|rd|th|er)?\s+(?:of\s+)?([a-z]+)\.?,?\s+(20\d\d)\b", t):
        return _date(m[3], _MONTH_BY_NAME.get(m[2]), m[1])
    if m := re.search(r"\b([a-z]+)\.?\s+(\d{1,2})(?:st|nd|rd|th)?,?\s+(20\d\d)\b", t):
        return _date(m[3], _MONTH_BY_NAME.get(m[1]), m[2])
    return None


def _date(year, month, day) -> date | None:
    try:
        year = int(year)
        return date(year + 2000 if year < 100 else year, int(month), int(day))
    except (TypeError, ValueError):
        return None


_UNITS = {
    "piece": "st stk stck stueck pc pcs pce piece pieces each ea unit units pz pce unite unites u paar pair pairs paire "
             "paires dose dosen kartusche kartuschen cartouche cartouches tube tubes can cans stange stangen h87 c62",
    "pack": "ve pack packs packung packungen paeckchen paket pakete pck pkg pk boite boites box boxes bte btes sachet "
            "sachets paquet paquets",
    "carton": "karton kartons ktn kt krt carton cartons ctn umkarton cs case cases",
    "hundred": "hundert hundred cent % %st c",
    "thousand": "tsd tausend tst mille thousand mil",
}
_GOODS = set("schraube schrauben vis screw screws bolt bolts boulon boulons mutter muttern nut nuts ecrou ecrous scheibe scheiben washer washers "
             "rondelle rondelles disque disques disc discs duebel cheville chevilles plug plugs binder kabelbinder ties collier colliers "
             "bohrer foret forets drill drills handschuh handschuhe gant gants glove gloves anker anchor anchors".split())
_UNIT_BY_WORD = {word: unit for unit, words in _UNITS.items() for word in words.split()}


def parse_unit(text: str | None) -> str | None:
    """piece, pack, carton, hundred or thousand; None when the unit is not known."""
    if not text:
        return None
    t = fold(text).strip()
    if m := re.fullmatch(r"(100|1000|1\.000|1,000)\s*([a-z.]+)", t):
        if _UNIT_BY_WORD.get(m[2].strip(".")) == "piece":
            return "hundred" if m[1] == "100" else "thousand"
        return None
    words = re.findall(r"[a-z%][a-z%0-9]*", t)
    units = {_UNIT_BY_WORD[w] for w in words if w in _UNIT_BY_WORD}
    if not units and words and set(words) <= _GOODS:
        return "piece"  # "50 discs": the goods themselves are counted
    return units.pop() if len(units) == 1 else None


def counted(text: str) -> list[tuple[Decimal, str, str]]:
    """Every "2 cartons" or "3.000 pieces" in a line of text, except the size of a pack or a price ("je 200 Stk", "/ 100 St")."""
    out = []
    for m in re.finditer(r"(?P<per>(?:/|\bje|\bper|\bpro|\bpar|\bof|\ba|\bpour)\s*)?(?<![\w.,-])(?P<n>\d[\d.,]*)\s*(?P<unit>[a-z]+)\b(?!\s*/)", fold(text)):
        kind, digits = _UNIT_BY_WORD.get(m["unit"]), re.sub(r"[.,](?=\d{3}(?!\d))", "", m["n"])
        if kind in ("piece", "pack", "carton") and not m["per"] and digits.isdigit():
            out.append((Decimal(digits), m["unit"], kind))
    return out


def parse_price_basis(text: str | None) -> Decimal | None:
    """How many pieces a printed price covers: "per 100", "/ 1000 St", "% Stk". Absent means one."""
    if not text or not text.strip():
        return Decimal(1)
    t = fold(text)
    if "%" in t:
        return Decimal(100)
    if m := re.search(r"\d[\d.,' ]*", t):
        digits = re.sub(r"\D", "", m[0])
        return Decimal(digits) if digits in {"1", "10", "100", "1000", "10000"} else None
    unit = parse_unit(t)
    return {"piece": Decimal(1), "hundred": Decimal(100), "thousand": Decimal(1000)}.get(unit)


def next_working_day(day: date) -> date:
    day += timedelta(days=1)
    while day.weekday() > 4:
        day += timedelta(days=1)
    return day
