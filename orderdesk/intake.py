"""Open an incoming email or file and get at what is inside."""

from __future__ import annotations

import csv
import email
import email.policy
import io
import re
import threading
from dataclasses import dataclass, field
from email.utils import parseaddr
from functools import lru_cache
from html.parser import HTMLParser

import openpyxl
import pypdfium2 as pdfium
from PIL import Image, ImageOps

MAX_BYTES = 15 * 1024 * 1024
MAX_PAGES = 12
MAX_ROWS = 2000
IMAGE_EDGE = 1600
IMAGE_TYPES = {"image/png", "image/jpeg", "image/webp", "image/tiff"}
_BY_EXTENSION = {"pdf": "application/pdf", "csv": "text/csv", "txt": "text/plain", "png": "image/png", "jpg": "image/jpeg",
                 "jpeg": "image/jpeg", "webp": "image/webp", "tif": "image/tiff", "tiff": "image/tiff",
                 "xlsx": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet", "eml": "message/rfc822"}


class UnreadableDocument(ValueError):
    """The file cannot be opened. The message is safe to show to a clerk."""


@dataclass
class Part:
    """One piece of an order: the email body or one attachment."""

    name: str
    mime: str
    content: bytes
    text: str = ""
    images: list[bytes] = field(default_factory=list)  # PNG pages, only when there is no text to read


@dataclass
class Incoming:
    sender: str = ""
    subject: str = ""
    message_id: str | None = None
    parts: list[Part] = field(default_factory=list)
    skipped: list[str] = field(default_factory=list)

    @property
    def text(self) -> str:
        return "\n\n".join(p.text for p in self.parts if p.text)

    @property
    def has_images(self) -> bool:
        return any(p.images for p in self.parts)


def open_file(filename: str, content: bytes, sender: str = "") -> Incoming:
    """An uploaded file: a saved email, or a document on its own."""
    if len(content) > MAX_BYTES:
        raise UnreadableDocument("The file is larger than 15 MB.")
    mime = _BY_EXTENSION.get(filename.rsplit(".", 1)[-1].lower())
    if mime is None:
        raise UnreadableDocument("This file type is not supported. Send an email, PDF, Excel, CSV, text or image file.")
    if mime == "message/rfc822":
        return open_email(content)
    return Incoming(sender=sender, subject=filename, parts=[open_part(filename, mime, content)])


@lru_cache(maxsize=32)
def reopened(name: str, content: bytes, sender: str) -> Incoming:
    """The same file is looked at several times: when it arrives, when it is read, and for every page on the screen."""
    return open_file(name, content, sender)


def open_email(raw: bytes) -> Incoming:
    if len(raw) > MAX_BYTES:
        raise UnreadableDocument("The email is larger than 15 MB.")
    msg = email.message_from_bytes(raw, policy=email.policy.default)
    out = Incoming(sender=parseaddr(str(msg.get("From", "")))[1].lower(), subject=str(msg.get("Subject", "")),
                   message_id=str(msg["Message-ID"]).strip() if msg["Message-ID"] else None)
    body = msg.get_body(preferencelist=("plain", "html"))
    if body is not None:
        text = body.get_content()
        if body.get_content_subtype() == "html":
            text = html_to_text(text)
        out.parts.append(Part("email", "text/plain", text.encode(), text.strip()))
    for part in msg.iter_attachments():
        name = part.get_filename() or "attachment"
        mime = _BY_EXTENSION.get(name.rsplit(".", 1)[-1].lower(), part.get_content_type())
        content = part.get_payload(decode=True) or b""
        try:
            out.parts.append(open_part(name, mime, content))
        except UnreadableDocument as exc:
            out.skipped.append(f"{name}: {exc}")
    return out


def open_part(name: str, mime: str, content: bytes) -> Part:
    part = Part(name, mime, content)
    try:
        if mime == "application/pdf":
            _read_pdf(part)
        elif mime.endswith("spreadsheetml.sheet"):
            part.text = _read_xlsx(content)
        elif mime == "text/csv":
            part.text = _read_csv(content)
        elif mime == "text/plain":
            part.text = _decode(content).strip()
        elif mime in IMAGE_TYPES:
            part.images = [_png(Image.open(io.BytesIO(content)))]
        else:
            raise UnreadableDocument(f"files of type {mime} are not supported")
    except UnreadableDocument:
        raise
    except Exception as exc:  # parsers raise anything on a damaged file
        raise UnreadableDocument("The file is damaged or not what its name says.") from exc
    return part


_pdfium = threading.Lock()  # PDFium is not thread-safe and crashes the process when two threads use it


def _read_pdf(part: Part) -> None:
    with _pdfium:
        _read_pdf_pages(part)


def _read_pdf_pages(part: Part) -> None:
    pdf = pdfium.PdfDocument(part.content)
    try:
        if len(pdf) > MAX_PAGES:
            raise UnreadableDocument(f"The PDF has {len(pdf)} pages; the limit is {MAX_PAGES}.")
        pages = [page.get_textpage().get_text_bounded().replace("\r\n", "\n") for page in pdf]
        # per page: one scanned page between typed ones must not vanish
        for number, (page, text) in enumerate(zip(pdf, pages), 1):
            if len(re.sub(r"\s", "", text)) < 20:
                scale = min(200 / 72, IMAGE_EDGE / max(page.get_size()))
                part.images.append(_png(page.render(scale=scale).to_pil()))
                pages[number - 1] = ""
        part.text = "\n\n".join(t.strip() for t in pages if t.strip())
    finally:
        pdf.close()


def _png(image: Image.Image) -> bytes:
    image = ImageOps.exif_transpose(image).convert("L")
    image.thumbnail((IMAGE_EDGE, IMAGE_EDGE))
    out = io.BytesIO()
    image.save(out, "PNG")
    return out.getvalue()


def _read_xlsx(content: bytes) -> str:
    book = openpyxl.load_workbook(io.BytesIO(content), data_only=True, read_only=True)
    out = []
    for sheet in book.worksheets:
        if sheet.sheet_state != "visible":
            out.append(f"(hidden sheet {sheet.title} was not read)")
            continue
        out.append(f"Sheet: {sheet.title}")
        for i, row in enumerate(sheet.iter_rows(values_only=True)):
            if i >= MAX_ROWS:
                raise UnreadableDocument(f"The sheet {sheet.title} has more than {MAX_ROWS} rows.")
            if any(c is not None for c in row):
                out.append(" | ".join("" if c is None else _cell(c) for c in row).rstrip(" |"))
    return "\n".join(out)


def _cell(value) -> str:
    if hasattr(value, "strftime"):
        return value.strftime("%Y-%m-%d")
    # a number cell has no printed form; write it so that it cannot be misread
    if isinstance(value, float):
        text = str(int(value)) if value.is_integer() else repr(value)
        return text + "0" if re.search(r"\.\d{3}$", text) else text  # 1.234 could pass for 1234
    return str(value)


def _read_csv(content: bytes) -> str:
    text = _decode(content)
    try:
        dialect = csv.Sniffer().sniff(text[:4000], delimiters=";,\t|")
    except csv.Error:
        dialect = csv.excel
    return "\n".join(" | ".join(row) for row in csv.reader(io.StringIO(text), dialect) if any(row))


def _decode(content: bytes) -> str:
    for encoding in ("utf-8-sig", "cp1252"):
        try:
            return content.decode(encoding)
        except UnicodeDecodeError:
            continue
    return content.decode("latin-1")


class _Text(HTMLParser):
    def __init__(self):
        super().__init__()
        self.out: list[str] = []
        self.hidden = 0

    def handle_starttag(self, tag, attrs):
        if tag in {"style", "script", "head", "title"}:
            self.hidden += 1
        elif tag in {"br", "p", "div", "tr", "li", "table"}:
            self.out.append("\n")
        elif tag in {"td", "th"}:
            self.out.append(" | ")

    def handle_endtag(self, tag):
        if tag in {"style", "script", "head", "title"} and self.hidden:
            self.hidden -= 1

    def handle_data(self, data):
        if not self.hidden:
            self.out.append(re.sub(r"\s+", " ", data))


def html_to_text(html: str) -> str:
    parser = _Text()
    parser.feed(html)
    text = "".join(parser.out)
    return re.sub(r"\n\s*\n+", "\n\n", "\n".join(line.strip(" |") for line in text.splitlines())).strip()
