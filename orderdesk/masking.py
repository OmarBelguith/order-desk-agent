"""Take personal data out of a text before a model sees it.

An order is about companies, articles and quantities. Nobody's name, phone
number or email address is needed to enter it, so none of them leaves the
building. What was masked is kept with the order for the clerk's screen.

Limits, stated plainly: this works on text. A photo or scan goes to the model
as an image, unmasked, and the pipeline records that it did. A name that is not
in the ERP's contact list and not next to a signature or contact label is missed.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

_EMAIL = re.compile(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+")
_IBAN = re.compile(r"\b[A-Z]{2}\d{2}(?: ?[A-Z0-9]{4}){3,7}(?: ?[A-Z0-9]{1,3})?\b")
# a phone number needs a label or a leading plus: without one, "0040 1000 200" is line 40 of an order
_PHONE = re.compile(
    r"(?P<label>\b(?:tel|telefon|phone|fon|mobil|mobile|handy|fax|tél|téléphone|portable)\b[.:\s]*|\b[tm]:\s*)"
    r"(?P<number>\+?[\d(][\d ()/.\-]{5,}\d)|(?P<intl>(?<![\w-])\+[1-9]\d[\d ()/.\-]{6,}\d)", re.I)
_NAME = r"(?:[A-ZÄÖÜÉÈ][\w'’\-]+\.?)(?:[ \t]+(?:von|van|de|der|den|le|la|[A-ZÄÖÜÉÈ][\w'’\-]*\.?)){0,3}"
_LABELLED = re.compile(
    r"(?P<label>\b(?:Ansprechpartner(?:in)?|Besteller(?:in)?|Bearbeiter(?:in)?|Sachbearbeiter(?:in)?|Einkäufer(?:in)?|"
    r"Contact|Buyer|Ordered by|Requested by|Attn\.?|z\. ?Hd\.?|Acheteur|Acheteuse|Interlocuteur|Commandé par|i\. ?A\.|i\. ?V\.|"
    r"Herrn?|Frau|Mr\.?|Mrs\.?|Ms\.?|Madame|Monsieur|Mme|M\.)[ \t]*:?[ \t]*)(?P<name>" + _NAME + ")")
_CLOSING = re.compile(
    r"(?P<closing>(?:Mit freundlichen Grüßen|Mit freundlichem Gruß|Freundliche Grüße|Viele Grüße|Beste Grüße|Schöne Grüße|"
    r"Grüße|Gruß|MfG|Kind regards|Best regards|Regards|Many thanks|Thanks|Cheers|Cordialement|Bien cordialement|"
    r"Salutations distinguées|Merci)[ \t,.!]*\n\s*)(?P<name>" + _NAME + r")(?=[ \t]*(?:\n|$))", re.I)
_COMPANY = re.compile(r"\b(?:GmbH|KG|AG|e\.K\.|SARL|SAS|Ltd|Limited|OHG|UG|SA)\b")


@dataclass
class Masked:
    text: str
    replaced: dict[str, str] = field(default_factory=dict)  # token -> original


class Masker:
    """Masks one order. The same value always gets the same token, across all its documents."""

    def __init__(self, known_names: list[str] | None = None):
        self.known = sorted({n for n in known_names or [] if n.strip()}, key=len, reverse=True)
        self.tokens: dict[str, str] = {}

    def _token(self, kind: str, value: str) -> str:
        for token, original in self.tokens.items():
            if original == value:
                return token
        token = f"[{kind}_{sum(t.startswith(f'[{kind}_') for t in self.tokens) + 1}]"
        self.tokens[token] = value
        return token

    def mask(self, text: str) -> Masked:
        before = dict(self.tokens)
        text = _EMAIL.sub(lambda m: self._token("EMAIL", m[0]), text)
        text = _IBAN.sub(lambda m: self._token("IBAN", m[0]), text)
        text = _PHONE.sub(lambda m: (m["label"] or "") + self._token("PHONE", m["number"] or m["intl"]), text)
        for name in self.known:
            text = re.sub(rf"(?<!\w){re.escape(name)}(?!\w)", lambda m: self._token("PERSON", m[0]), text, flags=re.I)

        def person(prefix: str):
            def replace(m: re.Match) -> str:
                rest = m.string[m.end():m.end() + 25].split("\n")[0]
                if _COMPANY.search(m["name"] + rest):
                    return m[0]  # a company, not a person
                return m[prefix] + self._token("PERSON", m["name"])
            return replace

        text = _LABELLED.sub(person("label"), text)
        text = _CLOSING.sub(person("closing"), text)
        return Masked(text, {t: v for t, v in self.tokens.items() if t not in before or t in text})
