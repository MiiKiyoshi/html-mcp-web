"""Read a received .docx, .hwpx, .pptx or .hwp under python-hwpx's input guards.

A received file is hostile input. The archive is opened through python-hwpx's ArchiveReader,
which refuses unsafe member names, repeated names, encrypted members and sizes or ratios
past its limits, and counts every byte inflated; each XML part passes python-hwpx's byte
guard (size, DTD) before lxml parses it with entities, DTDs and the network off, and its
depth guard after. Nothing outside the zip is read or fetched: a relationship target is
resolved inside the package's names, and an external one is only named. Every failure the
file causes is a ReceivedFileError with a message.

lxml and python-hwpx are imported inside the functions, so a module that needs only
ReceivedFileError loads without them.
"""
from __future__ import annotations

import contextlib
import io
import posixpath
import re
import unicodedata
import warnings
import zipfile
import zlib
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from lxml import etree

#: The most bytes one XML part may hold, read at each call. It equals python-hwpx's
#: hwpx.opc.security.MAX_XML_BYTES, whose default is bound when python-hwpx loads.
MAX_PART_BYTES = 64 * 1024 * 1024
#: The most XML bytes one received file may have parsed, summed over its parts, read at each
#: call. lxml's tree takes about thirty times the bytes it parses, and a part of tens of MiB
#: inflates from an upload of tens of KiB.
MAX_PACKAGE_XML_BYTES = 128 * 1024 * 1024
#: The most tags one received file may have parsed, summed over its parts and counted as "<"
#: in the bytes before parsing, read at each call. Bytes alone do not bound the tree: 32 MiB
#: of empty paragraphs is 5.6 million elements and about 1 GiB in lxml.
MAX_PACKAGE_XML_TAGS = 2_500_000

OLE_MAGIC = bytes.fromhex("d0cf11e0a1b11ae1")
HWPX_MIMETYPE = b"application/hwp+zip"
DOCX_MAIN = "word/document.xml"
PPTX_MAIN = "ppt/presentation.xml"
#: The content type of a .pptx's main part. A .pptm, .potx or .ppsx has another and is not received.
_PPTX_TYPE = "application/vnd.openxmlformats-officedocument.presentationml.presentation.main+xml"
_DECK_KINDS = {"presentation.macroEnabled": ".pptm", "template": ".potx", "template.macroEnabled": ".potm",
               "slideshow": ".ppsx", "slideshow.macroEnabled": ".ppsm"}
_OTHER_DECKS = re.compile(rf"\.({'|'.join(map(re.escape, sorted(_DECK_KINDS, key=len, reverse=True)))})\.main\+xml$")
_OFFICE_RELS = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
CONTENT_TYPES = "[Content_Types].xml"
HWPX_CONTENT = "Contents/content.hpf"
NOT_RECEIVABLE = "not a .docx, .hwpx, .pptx or .hwp file"
#: What the owner of a presentation of another kind is told: an old .ppt, one with macros, a template, a show.
OTHER_DECK = "a {kind} file is not received; save it in PowerPoint as .pptx and import that"
_DECLARED_ENCODING = re.compile(rb'<\?xml[^>]*?\sencoding\s*=\s*["\']([^"\']*)["\']')


class ReceivedFileError(ValueError):
    """A failure caused by the received file, or by an edit that cannot be written back."""


def cut(text: str, limit: int) -> str:
    """*text*, cut to *limit* characters with a sign that it is."""
    return text if len(text) <= limit else text[:limit - 1] + "\u2026"


def shown(text: str, limit: int = 120) -> str:
    """*text*, which may come from the received file, fit for a message: control, format and
    line or paragraph separator characters escaped and cut to *limit* characters."""
    escaped = "".join(
        f"\\x{ord(character):02x}" if ord(character) < 32 or 127 <= ord(character) < 160
        else f"\\u{ord(character):04x}" if unicodedata.category(character) in ("Cf", "Zl", "Zp")
        else character for character in text)
    return cut(escaped, limit)


def _failures() -> tuple[type[BaseException], ...]:
    """What a damaged or hostile file makes the readers raise: python-hwpx's guards and value
    errors and a name that is not UTF-8 are ValueErrors; zipfile raises NotImplementedError for
    a method or version it does not know and OSError or ValueError for a seek its offsets make
    impossible."""
    from lxml import etree

    return (ValueError, NotImplementedError, OSError, zipfile.BadZipFile, zlib.error, EOFError, KeyError,
            etree.XMLSyntaxError)


@contextlib.contextmanager
def _reading(prefix: str):
    """Turn what reading the file raises into a ReceivedFileError whose message starts with *prefix*."""
    try:
        yield
    except ReceivedFileError:
        raise
    except _failures() as error:
        raise ReceivedFileError(f"{prefix}{shown(str(error), 300)}") from error


def _local(element: etree._Element) -> str:
    return element.tag.rsplit("}", 1)[-1] if isinstance(element.tag, str) else ""


def parse_xml(data: bytes, part: str) -> etree._Element:
    """The root of the XML part *part*, parsed under python-hwpx's guards with entities,
    DTDs and the network off."""
    from hwpx.opc.security import guard_xml_bytes, guard_xml_depth
    from lxml import etree

    with _reading(f"{shown(part)}: "):
        _refuse_other_encodings(data, part)
        guard_xml_bytes(data, part_name=part, max_xml_bytes=MAX_PART_BYTES)
        parser = etree.XMLParser(resolve_entities=False, no_network=True, load_dtd=False, huge_tree=False,
                                 remove_blank_text=False)
        root = etree.fromstring(data, parser)
        guard_xml_depth(root, part_name=part)
    return root


def _refuse_other_encodings(data: bytes, part: str) -> None:
    """Word and Hangul write UTF-8, and python-hwpx's guards read the bytes as such."""
    declared = _DECLARED_ENCODING.match(data.removeprefix(b"\xef\xbb\xbf"))
    if (data[:2] in (b"\xff\xfe", b"\xfe\xff") or b"\x00" in data[:4]
            or declared and declared.group(1).lower().replace(b"_", b"-") not in (b"utf-8", b"utf8")):
        raise ReceivedFileError(f"{shown(part)} is not UTF-8; open the file in Word or Hangul and save it again")


def sniff(data: bytes) -> str:
    """"hwp", "hwpx", "docx" or "pptx": what the received bytes are."""
    if data[:8] == OLE_MAGIC:
        # The stream a .ppt keeps its slides in, as the container's directory writes its name.
        if "PowerPoint Document".encode("utf-16-le") in data and b"HWP Document File" not in data:
            raise ReceivedFileError(OTHER_DECK.format(kind=".ppt"))
        return "hwp"
    return Package(data).format


class Package:
    """A received .docx, .hwpx or .pptx: its entries read once each under one budget, its XML parts
    parsed once each."""

    def __init__(self, data: bytes):
        """Open the archive and tell its format; Package.open also finds its main parts."""
        from hwpx.opc.relationships import normalize_part_name
        from hwpx.opc.security import MAX_ZIP_MIMETYPE_BYTES, ArchiveReader

        self.data = data
        self._bytes: dict[str, bytes] = {}
        self._xml: dict[str, etree._Element] = {}
        self._parsed = 0
        self._tags = 0
        try:
            with _reading("the received file is refused: "):
                self._reader = ArchiveReader(io.BytesIO(data), duplicates="reject")
        except ReceivedFileError as error:
            if isinstance(error.__cause__, zipfile.BadZipFile):
                raise ReceivedFileError(NOT_RECEIVABLE) from error
            raise
        with _reading("the received file is refused: "):
            self.names: list[str] = self._reader.names()
        # OPC compares part names without case and forbids equivalent ones; a reader that
        # normalizes could read the twin instead of the part this one reads.
        keys: dict[str, str] = {}
        for name in self.names:
            key = normalize_part_name(name).lower()
            if key in keys:
                raise ReceivedFileError(
                    f"the received file is refused: {shown(keys[key])!r} and {shown(name)!r} name the same part")
            keys[key] = name
        if "mimetype" in self.names and self.read("mimetype", limit=MAX_ZIP_MIMETYPE_BYTES).strip() == HWPX_MIMETYPE:
            self.format = "hwpx"
        elif CONTENT_TYPES in self.names and any(
                _local(item) == "Override" and item.get("PartName") == f"/{DOCX_MAIN}"
                for item in self.xml(CONTENT_TYPES)):
            self.format = "docx"
        elif CONTENT_TYPES in self.names and any(
                _local(item) == "Override" and item.get("PartName") == f"/{PPTX_MAIN}"
                and item.get("ContentType") == _PPTX_TYPE for item in self.xml(CONTENT_TYPES)):
            self.format = "pptx"
        else:
            for item in self.xml(CONTENT_TYPES) if CONTENT_TYPES in self.names else ():
                other = _OTHER_DECKS.search(item.get("ContentType", "")) if item.get("PartName") == f"/{PPTX_MAIN}" else None
                if other is not None:
                    raise ReceivedFileError(OTHER_DECK.format(kind=_DECK_KINDS[other.group(1)]))
            raise ReceivedFileError(NOT_RECEIVABLE)
        self.main = ""
        self.sections: list[str] = []

    @classmethod
    def open(cls, data: bytes) -> Package:
        if data[:8] == OLE_MAGIC:
            raise ReceivedFileError("an .hwp file is converted to .hwpx before it is read")
        package = cls(data)
        if package.format == "docx":
            if DOCX_MAIN not in package.names:
                raise ReceivedFileError(f"{DOCX_MAIN} is missing from the received file")
            package.sections = [DOCX_MAIN]
        elif package.format == "pptx":
            if PPTX_MAIN not in package.names:
                raise ReceivedFileError(f"{PPTX_MAIN} is missing from the received file")
            package.main, package.sections = PPTX_MAIN, package._slides()
            return package
        else:
            package.sections = package._spine_sections()
        package.main = package.sections[0]
        return package

    def read(self, name: str, *, limit: int | None = None) -> bytes:
        """The uncompressed bytes of the entry *name*, read once."""
        if name not in self._bytes:
            if name not in self.names:
                raise ReceivedFileError(f"{shown(name)} is missing from the received file")
            with _reading(f"{shown(name)}: "):
                self._bytes[name] = self._reader.read(name, limit=limit)
        return self._bytes[name]

    def xml(self, name: str) -> etree._Element:
        """The root of the XML part *name*, parsed once."""
        if name not in self._xml:
            data = self.read(name)
            if self._parsed + len(data) > MAX_PACKAGE_XML_BYTES:
                raise ReceivedFileError(
                    f"{shown(name)}: the XML parts of the received file pass {MAX_PACKAGE_XML_BYTES} bytes together, "
                    "more than is read from one file")
            tags = data.count(b"<")
            if self._tags + tags > MAX_PACKAGE_XML_TAGS:
                raise ReceivedFileError(
                    f"{shown(name)}: the XML parts of the received file hold more than {MAX_PACKAGE_XML_TAGS} tags "
                    "together, more than is read from one file")
            self._parsed += len(data)
            self._tags += tags
            self._xml[name] = parse_xml(data, name)
        return self._xml[name]

    def manifest(self) -> dict[str, str]:
        """An .hwpx's opf:item ids and their hrefs as written; nothing for a .docx."""
        if self.format != "hwpx":
            return {}
        return {item.get("id", ""): item.get("href", "")
                for part in self.xml(HWPX_CONTENT) if _local(part) == "manifest"
                for item in part if _local(item) == "item"}

    def _spine_sections(self) -> list[str]:
        """The section parts in content.hpf's spine order, picked and resolved as python-hwpx does."""
        from hwpx.opc.relationships import is_section_part_name, resolve_part_name

        manifest = self.manifest()
        sections: list[str] = []
        for spine in self.xml(HWPX_CONTENT):
            if _local(spine) != "spine":
                continue
            for item in spine:
                if _local(item) != "itemref":
                    continue
                idref = item.get("idref", "")
                if idref not in manifest:
                    raise ReceivedFileError(f"{HWPX_CONTENT}: the spine names {shown(idref)!r}, which the manifest does not hold")
                name = resolve_part_name(HWPX_CONTENT, manifest[idref], known_parts=self.names)
                if is_section_part_name(name) and name not in sections:
                    if name not in self.names:
                        raise ReceivedFileError(f"{HWPX_CONTENT}: the spine names {shown(name)}, which the file does not hold")
                    sections.append(name)
        if not sections:
            raise ReceivedFileError(f"{HWPX_CONTENT} names no section")
        return sections

    def _slides(self) -> list[str]:
        """A .pptx's slide parts in the order they are shown."""
        links = self.relationships(PPTX_MAIN)
        slides = []
        if self.xml(PPTX_MAIN).tag.startswith("{http://purl.oclc.org/ooxml/"):
            raise ReceivedFileError("the deck is saved as a strict Open XML presentation, which the editor does not "
                                    "open; save it in PowerPoint as an ordinary .pptx and import that")
        for listed in self.xml(PPTX_MAIN):
            for item in listed if _local(listed) == "sldIdLst" else ():
                _, target, external = links.get(item.get(f"{{{_OFFICE_RELS}}}id"), ("", "", True))
                if external or target not in self.names:
                    raise ReceivedFileError(f"{PPTX_MAIN} names a slide the file does not hold")
                slides.append(target)
        return slides

    def relationships(self, part: str) -> dict[str, tuple[str, str, bool]]:
        """A .docx or .pptx part's relationships: each id's type, its target and whether that target is
        external. An internal target is resolved against the part's folder and kept inside the
        package; an external one is only named. Nothing for a part with none or an .hwpx."""
        folder, base = posixpath.split(part)
        rels = posixpath.join(folder, "_rels", f"{base}.rels")
        if self.format == "hwpx" or rels not in self.names:
            return {}
        found: dict[str, tuple[str, str, bool]] = {}
        for item in self.xml(rels):
            if _local(item) != "Relationship":
                continue
            rid, kind, target = item.get("Id"), item.get("Type"), item.get("Target")
            if rid is None or kind is None or target is None:
                raise ReceivedFileError(f"{shown(rels)}: a relationship lacks its Id, Type or Target")
            external = item.get("TargetMode") == "External"
            if not external:
                target = posixpath.normpath(posixpath.join("/", folder, target)).lstrip("/")
            found[rid] = (kind, target, external)
        return found


def convert_hwp(data: bytes) -> tuple[bytes, dict[str, dict[str, int]]]:
    """An .hwp converted by python-hwpx: the .hwpx bytes and what the conversion left out, as
    its report counts it."""
    import hwpx
    from hwpx.errors import Hwp5ConversionWarning, HwpxError

    try:
        with warnings.catch_warnings():
            warnings.simplefilter("ignore", Hwp5ConversionWarning)
            document = hwpx.HwpxDocument.open(data)
            converted = document.to_bytes()
    except (HwpxError, *_failures()) as error:
        raise ReceivedFileError(
            f"not a readable HWP 5.0 file: {shown(str(error), 300)}. A password-protected Word or PowerPoint file is an "
            "OLE file too; remove its password in the program that made it") from error
    report = document.conversion_report
    return converted, {"unconverted": dict(report.unconverted), "dropped": dict(report.dropped),
                       "damaged": dict(report.damaged)}
