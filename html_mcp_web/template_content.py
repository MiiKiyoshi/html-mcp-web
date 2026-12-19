"""Parse the shared content format used by HTML artifact templates."""

from __future__ import annotations

import html
import re
from dataclasses import dataclass, field
from html.parser import HTMLParser
from pathlib import Path


VOID_ELEMENTS = {
    "area", "base", "br", "col", "embed", "hr", "img", "input", "link", "meta", "param", "source", "track", "wbr",
}


@dataclass
class Element:
    tag: str
    attributes: dict[str, str]
    children: list[Element | str] = field(default_factory=list)

    def inner_html(self, excluded: set[int] | None = None) -> str:
        excluded = excluded if excluded is not None else set()
        return "".join(
            child if isinstance(child, str) else "" if id(child) in excluded else child.to_html()
            for child in self.children
        )

    def to_html(self) -> str:
        attributes = "".join(
            f' {name}="{html.escape(value, quote=True)}"' if value != "" else f" {name}"
            for name, value in self.attributes.items()
        )
        if self.tag in VOID_ELEMENTS:
            return f"<{self.tag}{attributes}>"
        return f"<{self.tag}{attributes}>{self.inner_html()}</{self.tag}>"

    def text(self) -> str:
        return "".join(child if isinstance(child, str) else child.text() for child in self.children)


class ContentParser(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=False)
        self.root = Element("document", {})
        self.stack = [self.root]

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        element = Element(tag, {name: value if value is not None else "" for name, value in attrs})
        self.stack[-1].children.append(element)
        if tag not in VOID_ELEMENTS:
            self.stack.append(element)

    def handle_startendtag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        self.handle_starttag(tag, attrs)
        if tag not in VOID_ELEMENTS:
            self.stack.pop()

    def handle_endtag(self, tag: str) -> None:
        if len(self.stack) == 1 or self.stack[-1].tag != tag:
            raise ValueError(f"unexpected closing tag: {tag}")
        self.stack.pop()

    def handle_data(self, data: str) -> None:
        self.stack[-1].children.append(data)

    def handle_entityref(self, name: str) -> None:
        self.stack[-1].children.append(f"&{name};")

    def handle_charref(self, name: str) -> None:
        self.stack[-1].children.append(f"&#{name};")

    def handle_comment(self, data: str) -> None:
        self.stack[-1].children.append(f"<!--{data}-->")

    def close(self) -> None:
        super().close()
        if len(self.stack) != 1:
            raise ValueError(f"unclosed tag: {self.stack[-1].tag}")


@dataclass(frozen=True)
class ContentSection:
    title: str
    body_html: str
    script_html: str
    layout: str = "body"
    attributes: dict[str, str] = field(default_factory=dict)


@dataclass(frozen=True)
class TemplateContent:
    title: str
    author: str
    metadata: list[str]
    cover_script_html: str
    sections: list[ContentSection]
    subtitle: str = ""
    # The language the content is written in, from the body's data-lang: it decides where
    # lines may break, and Korean breaks only between words.
    lang: str = "en"
    # How every table of the document is drawn, from the body's data-tables: "plain" sets
    # them as a paper does, and empty leaves them to the skin.
    tables: str = ""
    # A reference's markup by its key, from the body's ol.references.
    references: dict[str, str] = field(default_factory=dict)


def _elements(root: Element, tag: str) -> list[Element]:
    found = []
    for child in root.children:
        if not isinstance(child, Element):
            continue
        if child.tag == tag:
            found.append(child)
        found.extend(_elements(child, tag))
    return found


def _script_child(element: Element) -> Element | None:
    matches = [
        child for child in element.children
        if isinstance(child, Element)
        and child.tag == "aside"
        and "script" in child.attributes.get("class", "").split()
    ]
    if len(matches) > 1:
        raise ValueError("an element may contain at most one direct aside.script")
    return matches[0] if matches else None


def _group_head_rows(section: Element) -> None:
    # The rows of th cells at the top of a table are its head, written with thead or not:
    # a layout draws the rule under the head and gives the head rows their own spacing.
    for table in _elements(section, "table"):
        groups = [child for child in table.children if isinstance(child, Element)]
        if any(child.tag == "thead" for child in groups):
            continue
        holder = next((child for child in groups if child.tag == "tbody"), table)
        rows = [child for child in holder.children if isinstance(child, Element) and child.tag == "tr"]
        head = []
        for row in rows:
            cells = [child for child in row.children if isinstance(child, Element)]
            if not cells or any(cell.tag != "th" for cell in cells):
                break
            head.append(row)
        if not head or len(head) == len(rows):
            continue
        holder.children = [child for child in holder.children if not any(child is row for row in head)]
        thead = Element("thead", {}, head)
        if holder is table:
            table.children.insert(0, thead)
        else:
            table.children.insert(table.children.index(holder), thead)


def _mark_shifted_rows(section: Element) -> None:
    # The components align a num table's first column to the left and the rest to the
    # right, by :first-child. A row whose first column is taken by a cell spanning down from
    # above starts in a later column, and its first cell would take the first column's
    # alignment. That cell gets its column as data-column, which keeps its own column's
    # alignment. A rowspan reaches no further than its row group.
    def span(cell: Element, name: str) -> int:
        value = cell.attributes.get(name, "1").strip() or "1"
        if not value.isdigit():
            raise ValueError(f'a table cell\'s {name} is a whole number, not "{value}"')
        return int(value)

    for table in _elements(section, "table"):
        groups = [table] + [child for child in table.children if isinstance(child, Element)
                            and child.tag in {"thead", "tbody", "tfoot"}]
        for group in groups:
            rows = [child for child in group.children if isinstance(child, Element) and child.tag == "tr"]
            covered: dict[int, int] = {}
            for row in rows:
                column = 1
                cells = [child for child in row.children if isinstance(child, Element) and child.tag in {"td", "th"}]
                for index, cell in enumerate(cells):
                    while covered.get(column, 0) > 0:
                        column += 1
                    if index == 0 and column > 1:
                        cell.attributes["data-column"] = str(column)
                    down = span(cell, "rowspan") or len(rows)
                    across = span(cell, "colspan") or 1
                    if down > 1:
                        covered.update((spanned, down) for spanned in range(column, column + across))
                    column += across
                covered = {spanned: left - 1 for spanned, left in covered.items() if left > 1}


# The kinds of page a section may be: a body page, the two that fill the page (contents,
# divider), a body page listing the parts (outline) and the last page, drawn as the cover
# is (closing). A report takes none but body.
PAGE_KINDS = {"body", "contents", "divider", "outline", "closing"}


def parse_template_content(path: Path) -> TemplateContent:
    parser = ContentParser()
    parser.feed(path.read_text(encoding="utf-8"))
    parser.close()
    titles = _elements(parser.root, "title")
    bodies = _elements(parser.root, "body")
    if len(titles) != 1 or len(bodies) != 1:
        raise ValueError("content requires exactly one title and one body")
    body = bodies[0]
    if "data-author" not in body.attributes or "data-meta" not in body.attributes:
        raise ValueError("body requires data-author and data-meta")
    section_elements = [
        child for child in body.children
        if isinstance(child, Element) and child.tag == "section"
    ]
    if not section_elements:
        raise ValueError("content requires at least one direct section")
    sections = []
    for section in section_elements:
        # A page carrying its own title bar needs the title; a template's other page
        # kinds name themselves through their own markup.
        layout = section.attributes.get("data-layout", "body").strip() or "body"
        if layout not in PAGE_KINDS:
            raise ValueError(f'a section\'s data-layout is one of {", ".join(sorted(PAGE_KINDS))}, not "{layout}"')
        if layout in ("body", "outline") and "data-title" not in section.attributes:
            raise ValueError("each direct body section requires data-title")
        script = _script_child(section)
        _group_head_rows(section)
        _mark_shifted_rows(section)
        sections.append(ContentSection(
            title=section.attributes.get("data-title", "").strip(),
            body_html=section.inner_html({id(script)} if script is not None else set()).strip(),
            script_html=script.inner_html().strip() if script is not None else "",
            layout=layout,
            attributes=dict(section.attributes),
        ))
    cover_script = _script_child(body)
    lists = [child for child in body.children if isinstance(child, Element) and child.tag == "ol"
             and "references" in child.attributes.get("class", "").split()]
    if len(lists) > 1:
        raise ValueError("content takes at most one ol.references")
    references = {}
    for entry in lists[0].children if lists else []:
        if not isinstance(entry, Element):
            continue
        key = entry.attributes.get("id", "").strip()
        if entry.tag != "li" or not key:
            raise ValueError("each entry of ol.references is an li with an id")
        if key in references:
            raise ValueError(f'reference "{key}" is defined twice')
        references[key] = entry.inner_html().strip()
    tables = body.attributes.get("data-tables", "").strip()
    if tables not in {"", "plain"}:
        raise ValueError(f'body data-tables is "plain" or left out, not "{tables}"')
    return TemplateContent(
        title=html.unescape(titles[0].text()).strip(),
        author=body.attributes["data-author"].strip(),
        metadata=[value.strip() for value in body.attributes["data-meta"].split("|")],
        cover_script_html=cover_script.inner_html().strip() if cover_script is not None else "",
        sections=sections,
        subtitle=body.attributes.get("data-sub", "").strip(),
        lang=body.attributes.get("data-lang", "en").strip() or "en",
        tables=tables,
        references=references,
    )


@dataclass(frozen=True)
class DocumentContent:
    title: str
    # The language the content is written in, from the body's data-lang.
    lang: str
    # How every table is drawn, from the body's data-tables: "plain" or empty.
    tables: str
    header: Element | None
    footer: Element | None
    # The body's element children other than the header and the footer, in order.
    blocks: list[Element]
    # The page of an imported document, from the body's data-page, in mm: width, height, the
    # top, right, bottom and left margins and the header and footer distances. None: A4.
    page: tuple[float, ...] | None = None
    # The received document's defaults, from the body's data-look. None: the skeleton's.
    look: Look | None = None


@dataclass(frozen=True)
class Look:
    """A received document's defaults: its face's family (serif or sans), size in pt, line
    pitch as a ratio of the size, space before and after a paragraph in pt and alignment."""

    family: str
    size: float
    pitch: float
    before: float
    after: float
    align: str

    def __str__(self) -> str:
        numbers = (format(round(value, 2), "g") for value in (self.size, self.pitch, self.before, self.after))
        return " ".join((self.family, *numbers, self.align))


# One length of a page in mm, as the importers write it.
_MM = re.compile(r"[0-9]{1,5}(?:\.[0-9]{1,4})?")
#: What a body attribute only an import writes says when a new document carries it.
_IMPORTS_OWN = ("body {name} is an imported document's own, written by html-mcp-web import beside received.json; "
                "a new document is set on A4: remove it")


def read_page(value: str) -> tuple[float, ...]:
    """An imported document's data-page in mm: width, height, the top, right, bottom and left
    margins and the header and footer distances. Anything else, and a page whose margins leave
    no room for text, raises ValueError; the import and the build refuse both alike."""
    values = value.split()
    if len(values) != 8 or not all(_MM.fullmatch(item) for item in values) \
            or float(values[0]) == 0 or float(values[1]) == 0:
        raise ValueError("body data-page is eight lengths in mm: width height top right bottom left header footer")
    page = tuple(float(item) for item in values)
    width, height, top, right, bottom, left = page[:6]
    if width <= left + right or height <= top + bottom:
        raise ValueError(f"the page leaves no room for text: on its {width:g} x {height:g} mm sheet the margins take "
                         f"{left:g} + {right:g} mm across and {top:g} + {bottom:g} mm down")
    return page


LOOK_FORMAT = ("body data-look is the received defaults: serif or sans, the size in pt, the line pitch as a ratio of "
               "the size, the space before and after in pt, and left, center, right or justify")
_FAMILIES = ("serif", "sans")
_ALIGNS = ("left", "center", "right", "justify")


def read_look(value: str) -> Look:
    """An imported document's data-look; anything else raises ValueError. The importers, the
    reader of an import's content and the build read it alike."""
    values = value.split()
    if len(values) != 6 or values[0] not in _FAMILIES or values[5] not in _ALIGNS \
            or not all(_MM.fullmatch(item) for item in values[1:5]):
        raise ValueError(LOOK_FORMAT)
    size, pitch, before, after = (float(item) for item in values[1:5])
    if not (0 < size <= 4096 and 0 < pitch <= 10 and before <= 1584 and after <= 1584):
        raise ValueError(LOOK_FORMAT)
    return Look(values[0], size, pitch, before, after, values[5])


def parse_document_content(path: Path, imported: bool = False) -> DocumentContent:
    """The document content at *path*; *imported*: it is an import's, whose body carries the
    received page (data-page) and defaults (data-look)."""
    parser = ContentParser()
    parser.feed(path.read_text(encoding="utf-8"))
    parser.close()
    titles = _elements(parser.root, "title")
    bodies = _elements(parser.root, "body")
    if len(titles) != 1 or len(bodies) != 1:
        raise ValueError("content requires exactly one title and one body")
    body = bodies[0]
    children = [child for child in body.children if isinstance(child, Element)]
    for child in children:
        if child.tag == "section":
            raise ValueError(
                f'a document is a body of blocks in order: write the part "{child.attributes.get("data-title", "")}" '
                "as a heading (h1 to h6) followed by its blocks, without section"
            )
    for aside in _elements(body, "aside"):
        if "script" in aside.attributes.get("class", "").split():
            raise ValueError("a document has no speaker script")
    if _elements(body, "cite") or any(
        "references" in ol.attributes.get("class", "").split() for ol in _elements(body, "ol")
    ):
        raise ValueError("a document numbers no references: write a reference in the text, or as the content's own list")
    for rule in _elements(body, "hr"):
        if "page-break" not in rule.attributes.get("class", "").split():
            raise ValueError('hr in a document is a page break: write <hr class="page-break">')
    headers = [child for child in children if child.tag == "header"]
    footers = [child for child in children if child.tag == "footer"]
    if len(headers) > 1 or len(footers) > 1:
        raise ValueError("a document takes at most one header and one footer")
    if any(isinstance(child, str) and child.strip() and not child.lstrip().startswith("<!--")
           for child in body.children):
        raise ValueError("text outside a block element")
    tables = body.attributes.get("data-tables", "").strip()
    if tables not in {"", "plain"}:
        raise ValueError(f'body data-tables is "plain" or left out, not "{tables}"')
    if not imported:
        for name in ("data-page", "data-look"):
            if name in body.attributes:
                raise ValueError(_IMPORTS_OWN.format(name=name))
    page = body.attributes.get("data-page")
    if page is not None:
        page = read_page(page)
    look = body.attributes.get("data-look")
    if look is not None:
        look = read_look(look)
    _group_head_rows(body)
    _mark_shifted_rows(body)
    return DocumentContent(
        title=html.unescape(titles[0].text()).strip(),
        lang=body.attributes.get("data-lang", "en").strip() or "en",
        tables=tables,
        header=headers[0] if headers else None,
        footer=footers[0] if footers else None,
        blocks=[child for child in children if child.tag not in {"header", "footer"}],
        page=page,
        look=look,
    )
