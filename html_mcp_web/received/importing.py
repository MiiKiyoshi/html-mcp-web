"""What the Word and the Hangul importers share: what an import returns, the cap on the HTML it
writes and the byte counts of markup.py's writers that keep it, and the picture formats a page
shows.

MAX_HTML_BYTES is read at each call, so one value bounds both importers.
"""
from __future__ import annotations

import hashlib
import io
import re
import warnings
from dataclasses import dataclass, field

from html_mcp_web.received.package import ReceivedFileError, shown

#: The most bytes of HTML an import may write: an address repeats its whole path, so a few KB of
#: deeply nested blocks would otherwise write gigabytes.
MAX_HTML_BYTES = 64 * 1024 * 1024
#: Formats a browser shows, by Pillow's name, with the extension the media file takes.
SHOWN_FORMATS = {"PNG": "png", "JPEG": "jpg", "GIF": "gif", "BMP": "bmp", "WEBP": "webp"}
#: Formats Pillow names that a browser shows as one of the above: a phone's multi-picture JPEG.
_SAME_FORMAT = {"MPO": "JPEG"}
#: What a field's name, placeholder and choices turn into a space, as field_html does its value:
#: a C0 control character other than tab.
ATTRIBUTE_CONTROL = re.compile(r"[\x00-\x08\x0a-\x1f]")
#: JSON's two-character escapes; every other C0 character is written as \u00XX.
_JSON_SHORT = "\b\t\n\f\r"


@dataclass
class Imported:
    """The inner HTML of the content's body (header, blocks, footer), the pictures by file name
    for the media folder, the body's data-page value, the import report's lines, the body's
    data-look value and the headings' addresses."""

    html: str
    media: dict[str, bytes]
    page: str
    report: list[str]
    look: str
    # The addresses of the paragraphs that are headings (Word's outline levels, Hangul's 개요).
    headings: list[str] = field(default_factory=list)
    # The rules of a deck's faces, of a made file's runs (native/faces.py) and of a Hangul file's tables
    # (hwpx_tables.py), for the content's head.
    style: str = ""


#: Words naming a sans face, read first ("Microsoft Sans Serif" is sans), then words naming a serif
#: face; a face named by neither is sans, as most faces a file names are.
_SANS = ("sans", "gothic", "고딕", "돋움", "굴림", "arial", "helvetica", "calibri", "aptos", "verdana", "segoe")
_SERIF = ("serif", "times", "roman", "cambria", "georgia", "garamond", "palatino", "book", "minion", "batang",
          "바탕", "명조", "myeongjo", "mincho", "明朝", "song", "宋", "궁서", "gungsuh")


def family(face: str) -> str:
    """serif or sans: the family a received face's name says it is of, which the page draws in
    its own face of that family."""
    name = face.lower()
    if any(word in name for word in _SANS):
        return "sans"
    return "serif" if any(word in name for word in _SERIF) else "sans"


def image_format(data: bytes) -> str:
    """PNG, JPEG, GIF, BMP or WEBP as Pillow reads the header; else EMF, WMF or TIFF by their
    signatures, else "unknown format". Pillow only opens the header and never decodes."""
    from PIL import Image

    try:
        with warnings.catch_warnings():
            warnings.simplefilter("ignore")
            with Image.open(io.BytesIO(data), formats=list(SHOWN_FORMATS)) as image:
                found = _SAME_FORMAT.get(image.format, image.format)
                if found in SHOWN_FORMATS:
                    return found
    except Exception:  # noqa: BLE001 - Pillow raises many kinds on a damaged or hostile header
        pass
    if data[40:44] == b" EMF":
        return "EMF"
    if data[:4] == bytes.fromhex("d7cdc69a") or data[:4] in (b"\x01\x00\x09\x00", b"\x02\x00\x09\x00"):
        return "WMF"
    if data[:4] in (b"II*\x00", b"MM\x00*"):
        return "TIFF"
    return "unknown format"


def picture_file(data: bytes) -> tuple[str | None, str]:
    """A picture's media file name (its hash and the extension of its sniffed format), None when
    the page cannot show it, and the format."""
    found = image_format(data)
    if found not in SHOWN_FORMATS:
        return None, found
    return f"{hashlib.sha256(data).hexdigest()[:16]}.{SHOWN_FORMATS[found]}", found


def html_bytes(text: str) -> int:
    """The UTF-8 bytes text_html writes for *text*: a tab becomes the 22-byte tab span, a line
    feed <br>, and <, > and & their 4- or 5-byte references."""
    return (len(text.encode("utf-8")) + 21 * text.count("\t") + 3 * text.count("\n")
            + 3 * (text.count("<") + text.count(">")) + 4 * text.count("&"))


def attribute_bytes(text: str) -> int:
    """The UTF-8 bytes of *text* escaped as an attribute value: &, <, >, " and '."""
    return (len(text.encode("utf-8")) + 4 * text.count("&") + 3 * (text.count("<") + text.count(">"))
            + 5 * (text.count('"') + text.count("'")))


def _choice_bytes(choice: str) -> int:
    """The bytes a choice adds to data-choices once json.dumps (ensure_ascii off) and the
    attribute escape have written it, without its quotes: a quote becomes a backslash and &quot;."""
    controls = sum(choice.count(chr(code)) for code in range(0x20))
    short = sum(choice.count(char) for char in _JSON_SHORT)
    return attribute_bytes(choice) + choice.count('"') + choice.count("\\") + short + 5 * (controls - short)


def field_bytes(src: str, value: str, name: str = "", placeholder: str = "", choices: list[str] | None = None) -> int:
    """The UTF-8 bytes field_html writes for these arguments."""
    size = len('<span data-src="" data-field="text">') + attribute_bytes(src) + len("</span>")
    if name:
        size += len(' data-name=""') + attribute_bytes(name)
    if placeholder:
        size += len(' data-placeholder=""') + attribute_bytes(placeholder)
    if choices is not None:
        # [ "a", "b" ]: the brackets, ", " between and each choice's two quotes as &quot;.
        size += len(' data-choices=""') + 2 + 2 * max(0, len(choices) - 1)
        size += sum(12 + _choice_bytes(choice) for choice in choices)
    return size + len(value.encode("utf-8")) + 4 * value.count("&") + 3 * (value.count("<") + value.count(">"))


def checkbox_bytes(src: str, checked: bool, name: str = "", caption: str = "") -> int:
    """The UTF-8 bytes checkbox_html writes for these arguments."""
    size = len('<input type="checkbox" data-src="" data-field="checkbox">') + attribute_bytes(src)
    if name:
        size += len(' data-name=""') + attribute_bytes(name)
    if caption:
        size += len(' data-caption=""') + attribute_bytes(caption)
    return size + (len(" checked") if checked else 0)


class HtmlBudget:
    """The HTML an import has written, refused past MAX_HTML_BYTES as it is written."""

    written = 0

    def fits(self, texts: list[str], src: str) -> None:
        """Refuse before writing *texts* when their HTML would pass MAX_HTML_BYTES: a tab is
        written as a 22-byte span, so a little XML can expand many times over."""
        self.fits_bytes(sum(html_bytes(text) for text in texts), src)

    def fits_bytes(self, size: int, src: str) -> None:
        """Refuse before writing *size* bytes of HTML that would pass MAX_HTML_BYTES."""
        if self.written + size > MAX_HTML_BYTES:
            raise self.too_large(src)

    def wrote(self, text: str, src: str) -> str:
        """*text*, counted against MAX_HTML_BYTES as it is written."""
        self.written += len(text.encode("utf-8"))
        if self.written > MAX_HTML_BYTES:
            raise self.too_large(src)
        return text

    @staticmethod
    def too_large(src: str) -> ReceivedFileError:
        return ReceivedFileError(
            f"the received file's HTML passes {MAX_HTML_BYTES // (1024 * 1024)} MiB at {shown(src, 80)}; it holds "
            "too many blocks, or blocks nested too deep, to import")
