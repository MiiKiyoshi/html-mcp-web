"""A drawn slide's SVG, made safe to stand in the review page's own markup.

The painter (editors/host/pptx-paint.mjs) draws from a deck someone else made, so its SVG is read
as the deck itself is: hostile. It is parsed as XML under the received file's guards and written
anew from what is known here: an element of ELEMENTS in the SVG namespace, an attribute of
ATTRIBUTES in no namespace whose value matches its pattern, a picture whose name the caller mapped
to a file of its own, a reference to an id of the same slide. Everything else is left out, an
element with all it holds. No script, link, animation, style sheet, foreign markup, comment or
address of the deck's has a way through, and a pattern names the characters a value may have, never
those it may not.
"""
from __future__ import annotations

import html
import re
from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import TYPE_CHECKING

from .package import ReceivedFileError, parse_xml

if TYPE_CHECKING:
    from lxml import etree

_SVG = "{http://www.w3.org/2000/svg}"
_XML_SPACE = "{http://www.w3.org/XML/1998/namespace}space"

ELEMENTS = frozenset("""
    svg g defs path rect circle ellipse line polygon polyline image text tspan use
    linearGradient radialGradient stop pattern clipPath mask filter
    feBlend feColorMatrix feComponentTransfer feComposite feFlood feFuncA feFuncB feFuncG feFuncR
    feGaussianBlur feMerge feMergeNode feMorphology feOffset
    """.split())

_ID = r"s\d+-[\w-]+"
_NUMBERS = re.compile(r"[-+\d.eE, ]+%?", re.ASCII)
_WORDS = re.compile(r"[A-Za-z][A-Za-z\d -]*", re.ASCII)
_PATH = re.compile(r"[MmLlHhVvCcSsQqTtAaZz\d.eE, +-]*", re.ASCII)
_TRANSFORM = re.compile(r"(?:(?:matrix|translate|scale|rotate|skewX|skewY)\([-+\d.eE, ]+\) ?)+", re.ASCII)
_PAINT = re.compile(rf"none|#[\da-fA-F]{{3,8}}|rgba?\([\d., %]+\)|url\(#({_ID})\)", re.ASCII)
_REFERENCE = re.compile(rf"url\(#({_ID})\)", re.ASCII)
_LINK = re.compile(rf"#({_ID})", re.ASCII)
_NAME = re.compile(_ID, re.ASCII)
_FACE = re.compile(r"(pptx-f[\d-]+), sans-serif", re.ASCII)

ATTRIBUTES = {
    **dict.fromkeys("""
        x y dx dy x1 y1 x2 y2 cx cy r rx ry fx fy fr width height viewBox points offset opacity font-size
        stroke-width stroke-miterlimit stroke-dasharray stroke-dashoffset stroke-opacity fill-opacity
        stop-opacity flood-opacity stdDeviation slope intercept amplitude exponent tableValues values
        radius k1 k2 k3 k4 textLength
        """.split(), _NUMBERS),
    **dict.fromkeys("""
        preserveAspectRatio overflow visibility fill-rule clip-rule stroke-linecap stroke-linejoin
        shape-rendering text-anchor dominant-baseline font-weight font-style lengthAdjust gradientUnits
        spreadMethod patternUnits patternContentUnits clipPathUnits maskUnits maskContentUnits filterUnits
        primitiveUnits color-interpolation-filters type mode operator in in2 result
        """.split(), _WORDS),
    **dict.fromkeys(("transform", "gradientTransform", "patternTransform"), _TRANSFORM),
    **dict.fromkeys(("fill", "stroke", "stop-color", "flood-color"), _PAINT),
    **dict.fromkeys(("clip-path", "mask", "filter"), _REFERENCE),
    "d": _PATH,
    "id": _NAME,
}
#: What the painter writes in a style attribute, each property with the values it takes. A text
#: drawn twice for a soft edge is hidden in the copy by the one custom property.
_STYLES = {
    "white-space": re.compile("pre"),
    "direction": re.compile("rtl"),
    "unicode-bidi": re.compile("bidi-override"),
    "font-kerning": re.compile("none|normal"),
    "font-variant-ligatures": re.compile("[a-z -]+"),
    "font-feature-settings": re.compile(r'"[a-z]{4}" [01](?:, ?"[a-z]{4}" [01])*'),
    "image-orientation": re.compile("none"),
    "isolation": re.compile("isolate"),
    "mix-blend-mode": re.compile("[a-z-]+"),
    "visibility": re.compile(r"var\(--pptx-group-text,visible\)"),
    "--pptx-group-text": re.compile("hidden"),
}


@dataclass
class SafeSlide:
    """A slide's SVG as markup, and the characters each registered face (pptx-f…) draws in it."""

    svg: str
    faces: dict[str, set[str]] = field(default_factory=dict)


def safe_slide(data: bytes, number: int, pictures: Mapping[str, str]) -> SafeSlide:
    """The SVG *data* of slide *number*, written anew from what is allowed. *pictures* maps the
    names its pictures may have to the addresses they are written with; a picture by any other
    name is left out."""
    root = parse_xml(data, f"the drawing of slide {number}")
    if root.tag != f"{_SVG}svg":
        raise ReceivedFileError(f"the drawing of slide {number} is no SVG")
    slide = SafeSlide("")
    out: list[str] = []
    _write(root, out, slide.faces, None, f"s{number}-", pictures)
    slide.svg = "".join(out)
    return slide


def _write(node: etree._Element, out: list[str], faces: dict[str, set[str]], face: str | None, prefix: str,
           pictures: Mapping[str, str]) -> None:
    if not isinstance(node.tag, str) or not node.tag.startswith(_SVG):
        return
    name = node.tag[len(_SVG):]
    if name not in ELEMENTS:
        return
    attributes = []
    for key, value in node.attrib.items():
        if key == "href":
            continue
        if key == "font-family":
            found = _FACE.fullmatch(value)
            face = found.group(1) if found else None
            value = f"{face}, sans-serif" if face else "sans-serif"
        elif key == "style":
            value = _style(value)
        elif key == _XML_SPACE:
            key, value = "xml:space", "preserve" if value == "preserve" else ""
        else:
            pattern = ATTRIBUTES.get(key)
            matched = pattern.fullmatch(value) if pattern is not None else None
            # An id, and a reference to one, are the slide's own: no two slides share one, and none
            # is the page's.
            if matched is None or key == "id" and not value.startswith(prefix) \
                    or matched.re.groups and matched.group(1) and not matched.group(1).startswith(prefix):
                continue
        if value:
            attributes.append((key, value))
    if name == "image":
        address = pictures.get(node.get("href", ""))
        if address is None:
            return
        attributes.append(("href", address))
    elif name == "use":
        to = _LINK.fullmatch(node.get("href", ""))
        if to is None or not to.group(1).startswith(prefix):
            return
        attributes.append(("href", to.group(0)))
    # A list's mark is no word of the file's, as in a received document (labels.py).
    if name == "text" and node.get("data-run") == "bullet":
        attributes.append(("data-label", ""))
    out.append(f"<{name}{''.join(f' {key}=' + chr(34) + html.escape(value) + chr(34) for key, value in attributes)}>")
    words = name in ("text", "tspan")
    if words:
        _say(node.text, out, faces, face)
    for child in node:
        _write(child, out, faces, face, prefix, pictures)
        if words:
            _say(child.tail, out, faces, face)
    # Between two texts stands white space, as between two paragraphs, for whoever reads the page's text.
    out.append(f"</{name}>" + ("\n" if name == "text" else ""))


def _say(text: str | None, out: list[str], faces: dict[str, set[str]], face: str | None) -> None:
    if text:
        out.append(html.escape(text, quote=False))
        if face is not None:
            faces.setdefault(face, set()).update(text)


def _style(value: str) -> str:
    """The declarations of *value* the painter is known to write."""
    kept = []
    for declaration in value.split(";"):
        name, _, given = (part.strip() for part in declaration.partition(":"))
        pattern = _STYLES.get(name)
        if pattern is not None and pattern.fullmatch(given):
            kept.append(f"{name}:{given}")
    return ";".join(kept)
