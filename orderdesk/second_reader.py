"""A second pair of eyes for scans: a small text reader on this machine, next to the model.

A scan without prices has no sums that would prove it was read correctly. Two readers
that work in different ways and agree on every number are a proof of another kind.
The second reader never fills in a value and never overrules the model. It can only
confirm what the model read, row by row, or leave the question to a person.

It is optional: `pip install ".[scans]"` and ORDERDESK_SECOND_READER=1. The reader is
Indra by Datalab with its "tiny" weights. Code and these weights are Apache 2.0. Its
larger default weights are not, so they are never loaded here.
"""

from __future__ import annotations

import html
import io
import re
import threading
from collections.abc import Iterable
from dataclasses import dataclass

from .domain import ReadOrder
from .intake import Incoming
from .parsing import fold

WEIGHTS = "tiny"
# signs a text reader mixes up. They are only let pass in an article number that stays the only one of its kind, see `unconfirmed`
_ALIKE = str.maketrans({"0": "o", "1": "i", "l": "i", "5": "s", "8": "b"})


@dataclass(frozen=True)
class Page:
    text: str  # one line for each printed line, and for each table row
    rows: tuple[str, ...]  # the table rows alone, without the header


def page(markdown: str) -> Page:
    """What the reader returns is markdown with tables as HTML."""
    rows = [_plain(" ".join(re.findall(r"<td[^>]*>(.*?)</td>", row, re.S))) for row in re.findall(r"<tr>(.*?)</tr>", markdown, re.S)]
    text = re.sub(r"</tr>", "\n", re.sub(r"</t[dh]>", " ", markdown))
    lines = [_plain(line) for line in re.sub(r"(?m)^#+ ", "", re.sub(r"<[^>]+>", "", text)).splitlines()]
    return Page("\n".join(x for x in lines if x), tuple(r for r in rows if r))


def _plain(text: str) -> str:
    return " ".join(html.unescape(re.sub(r"<[^>]+>", " ", text)).split())


def unconfirmed_header(read: ReadOrder, pages: list[Page], mail: str = "") -> list[str]:
    """No sum proves an order number or a date, so for these two a second look counts on every scan."""
    text = " ".join([mail, *(p.text for p in pages)])
    return [what for what, value in (("the order number", read.po_number), ("the delivery date", read.delivery_date))
           if value and not _has(text, value)]


def unconfirmed(read: ReadOrder, pages: list[Page], mail: str = "", known: Iterable[str] = ()) -> list[str]:
    """What the second reader did not see the same way. Empty means that it confirms the whole order.

    Every line needs a printed row of its own with the same article numbers, quantity, unit
    and price, and every printed row needs a line. `known` are the article numbers on file.
    """
    out = unconfirmed_header(read, pages, mail)
    out += [f"that there is no {what}" for what, value in (("order number", read.po_number), ("delivery date", read.delivery_date)) if not value]
    known = list(known)
    rows = [row for p in pages for row in p.rows if re.search(r"\d", row)]
    for number, line in enumerate(read.lines, 1):
        codes = [c for c in (line.supplier_article, line.customer_article, line.ean) if c]
        hit = next((row for row in rows if codes and _ordered(row, line.quantity, line.unit)
                    and all(_has(row, code, alike=not _twins(code, known)) for code in codes)
                    and (not line.unit_price or _has(row, line.unit_price))
                    and (not line.delivery_date or _has(row, line.delivery_date))), None)
        if hit is None:
            out.append(f"line {number}")
        else:
            rows.remove(hit)  # each row proves one line
    if rows and not out:
        out.append(f"a row that is on no line: “{rows[0]}”")
    return out


def _ordered(row: str, quantity: str | None, unit: str | None) -> bool:
    """The number has to stand right before its unit, or a 2 could be the position and an 8 the thread size.
    A row that names the unit twice ("300 Stk ... 9,90 per 100 Stk") leaves open which number was ordered."""
    if not quantity or not unit:
        return False
    return _has(row, f"{quantity} {unit}") and f" {fold(row)} ".count(f" {fold(unit)} ") == 1


def _twins(code: str, known: Iterable[str]) -> bool:
    """Is there another number on file that differs from this one only in signs that look alike?"""
    return len({fold(k) for k in {code, *known} if fold(k).translate(_ALIKE) == fold(code).translate(_ALIKE)}) > 1


def _has(text: str, value: str, alike: bool = False) -> bool:
    """The value as whole words. "700" does not stand in "1.700", nor in "2 700"."""
    def words(t: str) -> list[str]:
        t = fold(t).translate(_ALIKE) if alike else fold(t)
        return [w for w in (w.strip(":;,.()|") for w in t.split()) if w]
    have, want = words(text), words(value)
    if not want:
        return False
    for i in range(len(have) - len(want) + 1):
        if have[i:i + len(want)] == want:
            before = have[i - 1] if i else ""
            if not (re.fullmatch(r"\d{3}", want[0]) and re.fullmatch(r"\d{1,3}", before)):
                return True
    return False


class SecondReader:
    """Indra, loaded once. It gets the same pictures as the model, and nothing leaves the machine."""

    def __init__(self, threads: int = 2):
        try:
            import indra_ocr
        except ImportError as exc:
            raise RuntimeError('The second reader is switched on but not installed. Run: pip install ".[scans]"') from exc
        self._reader = indra_ocr.load(variant=WEIGHTS, threads=threads, mode="ocr")
        self._lock = threading.Lock()

    def __call__(self, incoming: Incoming) -> list[Page]:
        import numpy
        from PIL import Image

        pages = []
        for part in incoming.parts:
            for image in part.images:
                grey = numpy.asarray(Image.open(io.BytesIO(image)).convert("L"))
                with self._lock:
                    pages.append(page(self._reader.ocr(grey).markdown))
        return pages
