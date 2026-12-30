"""Find the customer, the delivery address and the article behind what was read."""

from __future__ import annotations

import re
from dataclasses import dataclass

from rapidfuzz import fuzz

from .domain import Address, Article, Customer, ReadAddress, ReadLine, ReadOrder
from .parsing import fold

_LEGAL = re.compile(r"\b(gmbh|co|kg|ag|e ?k|sarl|sas|ltd|limited|ohg|ug|sa)\b")


def key(text: str | None) -> str:
    """Compare codes without spaces, dashes, dots or case."""
    return re.sub(r"[^a-z0-9]", "", fold(text or ""))


def _name(text: str) -> str:
    return re.sub(r"\s+", " ", _LEGAL.sub(" ", re.sub(r"[^a-z0-9 ]", " ", fold(text)))).strip()


@dataclass
class CustomerMatch:
    customer: Customer | None
    matched_by: str | None = None
    conflict: str | None = None


def match_customer(read: ReadOrder, sender: str, customers: list[Customer], own_name: str = "") -> CustomerMatch:
    """Collect every hint, then require them to agree.

    One strong hint is enough. Two that point to different customers are a
    conflict, whatever the model or the document says about it.
    """
    hints: dict[str, Customer] = {}
    domain = sender.rsplit("@", 1)[-1].lower() if "@" in sender else ""
    for c in customers:
        if domain and domain in c.domains:
            hints["sender address"] = c
        if read.vat_id and c.vat and key(read.vat_id) == key(c.vat):
            hints["VAT number"] = c
        if read.customer_number and key(read.customer_number) == key(c.number):
            hints["customer number"] = c
    if read.customer_name:
        wanted = _name(read.customer_name)
        scored = sorted(((fuzz.token_sort_ratio(wanted, _name(c.name)), c.number, c) for c in customers), reverse=True)
        if scored and scored[0][0] >= 90:
            hints["name"] = scored[0][2]
    if not hints:
        return CustomerMatch(None)
    if len({c.number for c in hints.values()}) > 1:
        found = "; ".join(f"{how}: {c.name}" for how, c in hints.items())
        return CustomerMatch(None, conflict=found)
    return CustomerMatch(next(iter(hints.values())), " and ".join(hints))


def match_address(read: ReadAddress | None, customer: Customer) -> Address | None:
    """The delivery address on file. Only an address already in the ERP counts.

    Customers write as much of it as they need to: "Forge Road", "Werk 2 in Seevetal". Every part they give has to fit,
    and it has to fit one address only.
    """
    main = customer.addresses[0] if customer.addresses else None
    if read is None or not (read.name or read.street or read.postcode or read.city):
        return main
    found = [a for a in customer.addresses if _fits(read, a, customer)]
    if len(found) > 1 and not (read.street or read.postcode or read.city) and main in found:
        return main  # only the company's name
    return found[0] if len(found) == 1 else None


def _fits(read: ReadAddress, a: Address, customer: Customer) -> bool:
    if read.postcode and key(read.postcode) != key(a.postcode):
        return False
    if read.city and not read.postcode and key(read.city) not in (key(a.city), key(a.city.split("(")[0])):
        return False
    if read.street and not _same_street(read.street, a.street):
        return False
    if read.name and not (read.street or read.postcode):  # with no street, the name has to be one we know
        known = set(_name(f"{a.name} {customer.name} {a.city}").split()) | {"de", "du", "in", "at", "the", "our"}
        return set(_name(read.name).split()) <= known
    return True


def names_site(text: str, a: Address, usual: Address) -> bool:
    """Whether a text names this address, and not the usual one, by its town, its street or the name of the site."""
    site = _name(a.name.split(",", 1)[1]) if "," in a.name else ""
    words = f" {_name(text)} "
    town = "" if key(a.city) == key(usual.city) else _name(a.city.split("(")[0])
    return any(part and f" {part} " in words for part in (site, town, _name(re.sub(r"\d+", " ", a.street))))


def _same_street(read: str, on_file: str) -> bool:
    """Customers put a building or site name in front: "Yard B, 8 Canal Street". Another house number is another address, none is not."""
    def same(part: str, filed: str) -> bool:
        numbers = re.findall(r"\d+", part)
        if numbers:
            return fuzz.ratio(_street(part), _street(filed)) >= 85 and numbers == re.findall(r"\d+", filed)
        return fuzz.ratio(_street(part), _street(re.sub(r"\d+", "", filed))) >= 85
    return any(same(part, filed) for part in [read, *read.split(",")] for filed in [on_file, *on_file.split(",")] if part.strip())


def _street(text: str) -> str:
    return re.sub(r"(strasse|str\.?)(?=\W|\d|$)", "str", fold(text)).replace(" ", "")


# ---------- articles ----------

_THREAD = re.compile(r"\bm\s?(\d{1,2})(?:\s?[x*/]\s?(\d{1,4}))?\b")
_SIZE = re.compile(r"(?<![\w,.])(\d{1,3}(?:[.,]\d+)?)\s?(?:mm\s?)?[x*]\s?(\d{1,4}(?:[.,]\d+)?)")
_NORM = re.compile(r"\b(?:din|iso|en)\s?(?:en\s?)?(\d{3,5})(?:-\d)?\b")
_ISO_TO_DIN = {"4017": "933", "4014": "931", "4762": "912", "4032": "934", "7089": "125", "7093": "9021", "10511": "985"}
_WORDS = {  # what customers write -> the word in our descriptions
    "hex bolt": "sechskantschraube", "hex bolts": "sechskantschraube", "hexagon screw": "sechskantschraube",
    "hexagon bolt": "sechskantschraube", "hex set screw": "sechskantschraube", "vis hexagonale": "sechskantschraube",
    "vis a tete hexagonale": "sechskantschraube", "socket cap": "zylinderschraube innensechskant",
    "inbus": "innensechskant", "imbus": "innensechskant", "hex nut": "sechskantmutter", "ecrou": "sechskantmutter",
    "nyloc": "sicherungsmutter", "lock nut": "sicherungsmutter", "stoppmutter": "sicherungsmutter",
    "ecrou frein": "sicherungsmutter", "washer": "unterlegscheibe", "u-scheibe": "unterlegscheibe",
    "rondelle": "unterlegscheibe", "rondelle large": "karosseriescheibe", "penny washer": "karosseriescheibe",
    "wood screw": "holzbauschraube", "timber screw": "holzbauschraube", "vis a bois": "holzbauschraube",
    "spanplattenschraube": "holzbauschraube", "wall plug": "nylonduebel", "cheville": "nylonduebel", "duebel": "nylonduebel",
    "anchor bolt": "bolzenanker", "through bolt": "bolzenanker", "threaded rod": "gewindestange",
    "studding": "gewindestange", "tige filetee": "gewindestange", "drill bit": "spiralbohrer", "foret": "spiralbohrer",
    "cutting disc": "trennscheibe", "disque a tronconner": "trennscheibe", "cable tie": "kabelbinder",
    "collier de serrage": "kabelbinder", "glove": "arbeitshandschuh", "gants": "arbeitshandschuh", "gant": "arbeitshandschuh",
    "handschuhe": "arbeitshandschuh", "silicone": "silikon", "lubricant": "schmierspray", "black": "schwarz",
    "stainless": "edelstahl", "inox a2": "edelstahl a2", "galvanised": "verzinkt", "galvanized": "verzinkt",
    "zinc plated": "verzinkt", "zingue": "verzinkt", "vz": "verzinkt", "verz.": "verzinkt", "bzp": "verzinkt",
}


@dataclass(frozen=True)
class Features:
    norm: str | None
    thread: str | None
    size: tuple[str, str] | None
    finish: str | None
    words: str


def features(description: str) -> Features:
    t = fold(description)
    for theirs in sorted(_WORDS, key=len, reverse=True):
        t = re.sub(rf"(?<![a-z]){re.escape(theirs)}(?:s|en|n)?(?![a-z])", _WORDS[theirs], t)
    norm = _NORM.search(t)
    norm = _ISO_TO_DIN.get(norm[1], norm[1]) if norm else None
    thread = _THREAD.search(t)
    size = _SIZE.search(t)
    pair = (thread[1], thread[2]) if thread and thread[2] else (_num(size[1]), _num(size[2])) if size else None
    if pair is None and (glove := re.search(r"\b(?:gr|groesse|size|taille)\b\.?\s?(\d{1,2})\b", t)):
        pair = ("size", glove[1])
    if re.search(r"\ba[24]\b|edelstahl", t):
        finish = "a4" if re.search(r"\ba4\b", t) else "a2"
    else:
        finish = "zn" if "verzinkt" in t else None
    return Features(norm, thread[1] if thread else None, pair, finish, " ".join(re.findall(r"[a-z]{4,}", t)))


def _num(text: str) -> str:
    return re.sub(r"\.0+$", "", text.replace(",", "."))


def conflicts(read: str, article: str) -> list[str]:
    """Facts both descriptions state and disagree on."""
    a, b = features(read), features(article)
    return [name for name, x, y in (("standard", a.norm, b.norm), ("thread", a.thread, b.thread), ("size", a.size, b.size),
                                    ("material", a.finish, b.finish)) if x and y and x != y]


@dataclass
class ArticleMatch:
    article: Article | None
    matched_by: str | None = None
    exact: bool = False
    conflict: str | None = None
    candidates: list[Article] | None = None


def match_article(line: ReadLine, articles: list[Article], aliases: dict[str, str]) -> ArticleMatch:
    """Numbers first: ours, the barcode, then the customer's own number learned from earlier orders.

    A description alone only ever produces a suggestion. All numbers that match
    must agree, and the description must not contradict them.
    """
    by_sku = {key(a.sku): a for a in articles}
    by_ean = {a.ean: a for a in articles if a.ean}
    learned = {key(code): by_sku[key(sku)] for code, sku in aliases.items() if key(sku) in by_sku}
    hits: dict[str, Article] = {}
    # customers put numbers in the wrong column, so each number is tried against each list
    for number in (line.supplier_article, line.customer_article, line.ean):
        if not number:
            continue
        k = key(number)
        if k in by_sku:
            hits.setdefault("our article number", by_sku[k])
        if k in by_ean:
            hits.setdefault("barcode", by_ean[k])
        if k in learned:
            hits.setdefault("the customer's article number", learned[k])
    if hits:
        found = {a.sku for a in hits.values()}
        article = next(iter(hits.values()))
        how = " and ".join(hits)
        if len(found) > 1:
            return ArticleMatch(None, conflict="The article numbers on this line point to different articles: "
                                + ", ".join(sorted(found)) + ".", candidates=list({a.sku: a for a in hits.values()}.values()))
        if line.description and (diff := conflicts(line.description, article.description)):
            return ArticleMatch(article, how, exact=True, conflict=f"The {' and '.join(diff)} in the description "
                                f"does not fit {article.sku} ({article.description}).", candidates=[article])
        return ArticleMatch(article, how, exact=True)
    candidates = suggest(line.description or "", articles)
    return ArticleMatch(None, candidates=candidates)


def suggest(description: str, articles: list[Article], limit: int = 8) -> list[Article]:
    """Active articles that do not contradict the description, best first."""
    if not description.strip():
        return []
    wanted = features(description)
    scored = []
    for a in articles:
        if not a.active or conflicts(description, a.description):
            continue
        have = features(a.description)
        score = fuzz.token_set_ratio(wanted.words, have.words) if wanted.words else 0
        score += 40 * (wanted.size is not None and wanted.size == have.size)
        score += 30 * (wanted.norm is not None and wanted.norm == have.norm)
        score += 10 * (wanted.finish is not None and wanted.finish == have.finish)
        if score >= 60:
            scored.append((-score, a.sku, a))
    return [a for _, _, a in sorted(scored, key=lambda s: s[:2])[:limit]]
