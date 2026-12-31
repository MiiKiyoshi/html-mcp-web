"""Compile a content file into self-contained slides with a skin.

Usage: python -m html_mcp_web.slides <content.html> <slides.html> --skin <dir>

What a component is, and math, citations and figures, come from html_mcp_web.kits, which
a report is built from too; where they sit on a 1280x720 page comes from skeleton.css
and this module. A skin directory
supplies:

    skin.css     variable overrides and chrome styling (required)
    skin.json    chrome slots and footer labels (optional)
    assets/      images the slots refer to (optional)

skin.json keys, all optional:

    "font_links":   list of <link> or <style> tags to add to <head>
    "footer_label": text at the right of the footer bar on body pages
    "cover_footer_label": text at the right of the cover's footer bar
    "chrome": {slot: image} where image is a filename under assets/ and slot is one of
        cover_band_left      image over the cover band's left area
        cover_band_right     image in the cover band's right area
        cover_band_ornament  image at the cover band's top right
        cover_bottom_left    images stacked at the cover's bottom left (list allowed)
        tbar_logo            image at the right of the title bar
        page_bottom_left     images stacked at a body page's bottom left (list allowed)
        full_bottom_left     same, on full-bleed pages (defaults to page_bottom_left)
        full_art             image filling a full-bleed page behind its content

Images are embedded as data URIs so the output opens anywhere.
"""

import argparse
import base64
import html
import io
import json
import os
import re
import sys
from pathlib import Path

from ..kits import COMPONENTS, check_svg_math, document_assets, inline_woff2, opens_with_callout, prepare_body
from ..shared import shared_file
from ..template_content import ContentParser, Element, parse_template_content

HERE = Path(__file__).parent
SKELETON = HERE / "skeleton.css"
# The faces a generic family in the content is set in: a deck embeds its sans and its code face.
FAMILIES = {"sans-serif": "var(--sans)", "monospace": "var(--mono)"}

# A page is 1280x720 and the file may be opened in a window narrower than that. The
# skeleton scales it by --deck-fit; only the number needs measuring, and only when the
# deck stands on its own: the review viewer marks the document and fits it itself, and
# the pptx export lays the page out at its full size, so both leave the factor at 1.
#
# Every script of the deck also leaves in htmlMcpPageSetup what it does to one page. The
# review viewer puts an edited page in place of the old one rather than loading the deck
# again, and sets the new page up with these. The list being there tells the viewer that
# the deck's scripts all do so.
FIT_SCRIPT = """<script>
window.htmlMcpPageSetup ??= [];
(() => {
  const root = document.documentElement;
  if (root.hasAttribute("data-html-mcp-layout")) return;
  const fit = () => root.style.setProperty(
    "--deck-fit", String(Math.min(1, (root.clientWidth - 24) / 1280)));
  addEventListener("resize", fit);
  fit();
})();
</script>"""

# A contents list with sub-items takes two columns only when one column overflows its
# area, which only the page can tell, in the skin's own type. Two columns for a list
# that fit in one set three items as two and one, the third beside the first and the
# lower half of the page empty. The area is measured again when fonts arrive and when a
# page that was not drawn gets a size; its own size does not change with its columns.
CONTENTS_FIT_SCRIPT = """<script>
(() => {
  const fit = (area) => {
    if (area.clientHeight === 0) return;
    const page = area.closest("section");
    area.classList.remove("columns");
    page.classList.remove("columns");
    if (area.scrollHeight <= area.clientHeight + 1) return;
    area.classList.add("columns");
    page.classList.add("columns");
  };
  const areas = (root) => root.querySelectorAll("[data-contents-fit]");
  const sized = new ResizeObserver((entries) => entries.forEach((entry) => fit(entry.target)));
  const setup = (root) => areas(root).forEach((area) => { fit(area); sized.observe(area); });
  setup(document);
  const all = () => areas(document).forEach(fit);
  document.fonts.ready.then(all);
  document.fonts.addEventListener("loadingdone", all);
  (window.htmlMcpPageSetup ??= []).push(setup);
})();
</script>"""

# A box that spreads its blocks over its height (the body's rest, a column of .two) took a
# notes list as one block: the room collected above and below it, far from the heading it
# belongs to, while its items stayed packed. The room now goes first between the items of
# the lists directly in the box, up to one line each, and only what is left is spread
# around the blocks. Only the page can tell the room, in the skin's own type, so it is
# measured again when fonts arrive, when the box or one of its other blocks changes size,
# and when the page has loaded its pictures.
NOTES_SPREAD_SCRIPT = """<script>
(() => {
  const BOXES = ".body > .rest, .two > div";
  // An item's own gap, as its author set it, which the spread adds to and goes back to.
  const authored = new WeakMap();
  // The gap each list was last given beyond its items' own.
  const given = new WeakMap();
  const spread = (box) => {
    const lists = Array.from(box.children).filter((child) => child.matches("ul.notes"));
    const items = lists.map((list) => Array.from(list.children).filter((child) => child.tagName === "LI"));
    for (const item of items.flat()) {
      if (!authored.has(item)) authored.set(item, item.style.marginBottom);
      item.style.marginBottom = authored.get(item);
    }
    const gaps = items.reduce((sum, members) => sum + Math.max(0, members.length - 1), 0);
    if (gaps === 0 || box.offsetHeight === 0) return;
    // Heights in the page's own pixels: an svg has no offsetHeight, so each block is measured
    // as drawn and the scale of the page, the deck's or the viewer's, taken back out. The
    // scale is the box as drawn over its height as laid out, which its style gives exactly:
    // offsetHeight rounds it to a whole pixel, and a column 155.08px tall read as 155px left
    // a pixel of its room unspread.
    const style = getComputedStyle(box);
    const laid = parseFloat(style.height) + (style.boxSizing === "border-box" ? 0
      : parseFloat(style.paddingTop) + parseFloat(style.paddingBottom)
        + parseFloat(style.borderTopWidth) + parseFloat(style.borderBottomWidth));
    const scale = box.getBoundingClientRect().height / laid;
    // The room is what the box leaves under its last block, as laid out, and kept to whole
    // pixels below it. Two columns of a row that both spread notes took turns without end on
    // a reader's screen, the items moving every frame: clientHeight rounds the height to a
    // whole pixel, a column that filled the rounded room made the row up to half a pixel
    // taller, and the other column spread into that. A gap that would move by less than half
    // a pixel keeps the one it was given, so no such step is taken again. The box spreads its
    // blocks over the room itself, so they are read packed at its top for a moment. Added up
    // from their styles, their margins came to more than their layout, which Chrome sets in
    // sixty-fourths of a pixel: a room of 4px read as 3.998 left a pixel unspread.
    const placed = Array.from(box.children).filter((child) => {
      const own = getComputedStyle(child);
      return own.display !== "none" && own.position !== "absolute" && own.position !== "fixed";
    });
    const last = placed[placed.length - 1];
    const justify = box.style.justifyContent;
    box.style.justifyContent = "flex-start";
    const under = (box.getBoundingClientRect().bottom - last.getBoundingClientRect().bottom) / scale
      - parseFloat(style.borderBottomWidth) - parseFloat(style.paddingBottom) - parseFloat(getComputedStyle(last).marginBottom);
    box.style.justifyContent = justify;
    // Each height comes rounded to single precision, and a room of 4px read as 3.99999 would
    // leave a whole pixel unspread: a thousandth of a pixel is far below any height a page
    // sets and far above that rounding.
    const room = Math.floor(under + 0.001);
    lists.forEach((list, at) => {
      const own = getComputedStyle(list);
      const line = parseFloat(own.lineHeight) || parseFloat(own.fontSize) * 1.2;
      let extra = room > 0 ? Math.min(line, room / gaps) : 0;
      if (Math.abs(extra - (given.get(list) ?? 0)) < 0.5) extra = given.get(list) ?? 0;
      given.set(list, extra);
      if (extra === 0) return;
      for (const item of items[at].slice(0, -1)) {
        item.style.marginBottom = `${parseFloat(getComputedStyle(item).marginBottom) + extra}px`;
      }
    });
  };
  const boxes = (root) => Array.from(root.querySelectorAll(BOXES))
    .filter((box) => Array.from(box.children).some((child) => child.matches("ul.notes")));
  // The lists are not watched: their height is what the spread sets.
  const sized = new ResizeObserver((entries) => {
    new Set(entries.map((entry) => entry.target.closest(BOXES) ?? entry.target)).forEach(spread);
  });
  const setup = (root) => boxes(root).forEach((box) => {
    spread(box);
    sized.observe(box);
    Array.from(box.children).filter((child) => !child.matches("ul.notes")).forEach((child) => sized.observe(child));
  });
  setup(document);
  const all = () => boxes(document).forEach(spread);
  document.fonts.ready.then(all);
  document.fonts.addEventListener("loadingdone", all);
  addEventListener("load", all);
  (window.htmlMcpPageSetup ??= []).push(setup);
})();
</script>"""

# The items of one list that open with a label (span.hang.labelled) set their words at one
# place, so the lines after the labels do not step right with each longer label: every label
# takes the room of the widest. When the widest is more than STEP wider than the narrowest,
# that room would leave a gap after the short labels, so each label keeps its own room and the
# item's arrow lines start one em in from its first letter instead. Only the page can tell a
# label's width, in the skin's own type, so it is measured again when fonts arrive.
HANG_ALIGN_SCRIPT = """<script>
(() => {
  const STEP = 4;
  const align = (list) => {
    const hangs = Array.from(list.children).filter((child) => child.tagName === "LI")
      .map((item) => item.querySelector(":scope > .hang.labelled")).filter(Boolean);
    list.style.removeProperty("--hang-label");
    list.classList.remove("hang-step");
    hangs.forEach((hang) => hang.style.removeProperty("--hang-own"));
    if (hangs.length < 2) return;
    const widths = hangs.map((hang) => parseFloat(getComputedStyle(hang.firstElementChild).width));
    const widest = Math.max(...widths);
    if (widest - Math.min(...widths) <= STEP * parseFloat(getComputedStyle(list).fontSize)) {
      list.style.setProperty("--hang-label", `${widest}px`);
      return;
    }
    list.classList.add("hang-step");
    hangs.forEach((hang, at) => hang.style.setProperty("--hang-own", `${widths[at]}px`));
  };
  const lists = (root) => new Set(Array.from(root.querySelectorAll("li > .hang.labelled"), (hang) => hang.parentElement.parentElement));
  const setup = (root) => lists(root).forEach(align);
  setup(document);
  const all = () => setup(document);
  document.fonts.ready.then(all);
  document.fonts.addEventListener("loadingdone", all);
  (window.htmlMcpPageSetup ??= []).push(setup);
})();
</script>"""

# A table is as wide as its contents and stands in the middle of its place, so its head and its
# units, blocks of their own above it, ran to the edges of the place and away from the table.
# The head starts where the table does and the units end where it does. One longer than the
# table runs on past the table's other side, and is moved over only when the place ends there:
# wrapped to the table's width instead, a long key took lines the page had no room for. Only
# the page can tell these widths, so they are measured again when the table changes size.
TABLE_LABELS_SCRIPT = """<script>
(() => {
  const LABEL = ".table-head, .units";
  const under = (label) => {
    let block = label.nextElementSibling;
    while (block?.matches(LABEL)) block = block.nextElementSibling;
    return block?.matches("table, div:has(> table)") ? block : null;
  };
  const align = (label) => {
    const { style } = label;
    ["width", "margin-left", "margin-right"].forEach((name) => style.removeProperty(name));
    const place = label.offsetWidth, table = under(label).offsetWidth;
    if (table === 0 || table >= place) return;
    style.width = "max-content";
    const width = Math.min(place, Math.max(table, Math.ceil(parseFloat(getComputedStyle(label).width))));
    const beside = (place - table) / 2;
    const left = label.matches(".units") ? Math.max(0, beside + table - width) : Math.min(beside, place - width);
    style.width = `${width}px`;
    style.marginLeft = `${left}px`;
    style.marginRight = `${place - width - left}px`;
  };
  const labels = (root) => Array.from(root.querySelectorAll(LABEL)).filter((label) => under(label) !== null);
  const sized = new ResizeObserver(() => labels(document).forEach(align));
  const setup = (root) => labels(root).forEach((label) => { align(label); sized.observe(under(label)); });
  setup(document);
  (window.htmlMcpPageSetup ??= []).push(setup);
})();
</script>"""

# Widths the embedded images are downscaled to; a slot only needs what its box shows.
SLOT_WIDTHS = {
    "cover_band_left": 500,
    "cover_band_right": 500,
    "cover_band_ornament": 300,
    "cover_bottom_left": 300,
    "tbar_logo": 340,
    "page_bottom_left": 300,
    "full_bottom_left": 300,
    "full_art": 1280,
}


def data_uri(path: Path, width: int) -> str:
    """A skin image at the slot's width. Scaling and encoding the skin's images was the
    larger part of every build, so each result is kept per source file (path, size, mtime)
    and width under the user's cache directory."""
    import hashlib

    stat = path.stat()
    key = hashlib.sha256(f"{path.resolve()}|{stat.st_size}|{stat.st_mtime_ns}|{width}".encode("utf-8")).hexdigest()
    cache = Path.home() / ".cache" / "html-mcp-web" / "skin-images" / f"{key}.txt"
    if cache.is_file():
        return shared_file.read_text(cache, encoding="ascii")
    from PIL import Image

    image = Image.open(path).convert("RGBA")
    image.thumbnail((width, width))
    buffer = io.BytesIO()
    image.save(buffer, "PNG", optimize=True)
    uri = "data:image/png;base64," + base64.b64encode(buffer.getvalue()).decode()
    # Two builds can run at once, so the entry is written whole and then put in place.
    cache.parent.mkdir(parents=True, exist_ok=True)
    staging = cache.with_name(f"{cache.name}.{os.getpid()}")
    staging.write_text(uri, encoding="ascii")
    shared_file.replace(staging, cache)
    return uri


class Skin:
    def __init__(self, directory: Path):
        self.directory = directory
        self.css = inline_woff2((directory / "skin.css").read_text(encoding="utf-8"), directory / "fonts")
        config_path = directory / "skin.json"
        self.config = json.loads(config_path.read_text(encoding="utf-8")) if config_path.is_file() else {}
        self._images: dict[str, str] = {}

    def label(self, key: str) -> str:
        return self.config.get(key, "")

    def head_extra(self) -> str:
        return "\n".join(self.config.get("font_links", []))

    def slot(self, name: str) -> list[str]:
        """Data URIs for the images a slot holds; empty when the skin leaves it unfilled."""
        chrome = self.config.get("chrome", {})
        if name not in chrome:
            if name == "full_bottom_left" and "page_bottom_left" in chrome:
                return self.slot("page_bottom_left")
            return []
        names = chrome[name]
        if isinstance(names, str):
            names = [names]
        uris = []
        for image_name in names:
            if image_name not in self._images:
                self._images[image_name] = data_uri(self.directory / "assets" / image_name, SLOT_WIDTHS[name])
            uris.append(self._images[image_name])
        return uris


def images(uris: list[str], class_name: str) -> str:
    return "".join(f'<img class="{class_name}" src="{uri}" alt="">' for uri in uris)


def stack(uris: list[str], class_name: str) -> str:
    if not uris:
        return ""
    inner = "".join(f'<img src="{uri}" alt="">' for uri in uris)
    # Chrome stacked in a page corner is marked so the layout check keeps text off it.
    return f'<div class="{class_name}" data-layout-keepout>{inner}</div>'


def label_html(text: str) -> str:
    return f'<span class="bbar-label">{text}</span>' if text else ""


def script_block(script_html: str) -> str:
    # A script rides directly after its page in the flow, so the browser keeps the two
    # together at any window size without a line of positioning code.
    if not script_html:
        return ""
    return f'\n    <div class="script-block">\n      <div class="script-text">{script_html}</div>\n    </div>'


# A line of a list item that opens with an arrow goes on from the line before it.
ARROWS = ("→", "&rarr;", "&#8594;", "&#x2192;")
# A label is a few words before a colon at the start of an item, as in "Problem: ...". A
# longer opening is a sentence that holds a colon, and the lines after it start under the
# item's first letter.
LABEL_LENGTH = 20
LABEL_COLON = re.compile(r":(?:\s|&nbsp;)+")
INLINE_IN_LABEL = {"strong", "b", "em", "i", "code", "span", "sub", "sup", "mark"}
BLOCK_IN_ITEM = {"ul", "ol", "p", "div", "table", "figure", "pre"}


def hang(lead: list, after: list, labelled: bool = False) -> Element:
    while after and isinstance(after[0], str) and not after[0].strip():
        after = after[1:]
    if after and isinstance(after[0], str):
        after = [after[0].lstrip(), *after[1:]]
    return Element("span", {"class": "hang labelled" if labelled else "hang"}, [Element("span", {"class": "hang-label"}, [*lead, "&nbsp;"]),
                                               Element("span", {"class": "hang-text"}, after)])


def label_of(line: list) -> tuple[list, list] | None:
    """The label opening a line and the rest of it, or None. A line that holds a second label,
    as a row of definitions does, has none."""
    for at, node in enumerate(line):
        if isinstance(node, Element):
            if node.tag not in INLINE_IN_LABEL or "callout" in node.attributes.get("class", "").split() \
                    or ":" in node.text():
                return None
            continue
        colon = LABEL_COLON.search(node)
        if colon is None:
            if ":" in node:
                return None
            continue
        lead = [*line[:at], node[:colon.start() + 1]]
        after = [node[colon.end():], *line[at + 1:]]
        words = "".join(part if isinstance(part, str) else part.text() for part in lead).replace("$", "").strip()
        if not words[:-1].strip() or len(words) > LABEL_LENGTH:
            return None
        if any(LABEL_COLON.search(part if isinstance(part, str) else part.text()) for part in after):
            return None
        return lead, after
    return None


def arrow_of(line: list) -> tuple[str, list] | None:
    """The arrow opening a line and the rest of it, or None."""
    for at, node in enumerate(line):
        if isinstance(node, Element):
            return None
        text = node.lstrip()
        if not text:
            continue
        arrow = next((arrow for arrow in ARROWS if text.startswith(arrow)), None)
        if arrow is None:
            return None
        return arrow, [text[len(arrow):], *line[at + 1:]]
    return None


def hang_lines(lines: list[list]) -> list:
    """The lines of an item, which br elements separated, joined again with each line that
    opens with an arrow set to hang after it."""
    joined: list = []
    ended = True
    for line in lines:
        arrow = arrow_of(line)
        if arrow is not None:
            joined.append(hang([arrow[0]], arrow[1]))
            ended = True
            continue
        if not ended:
            joined.append(Element("br", {}, []))
        joined.extend(line)
        ended = False
    return joined


def hang_items(body_html: str) -> str:
    """Each list item's lines after a label or an arrow start under the words after it: an
    item opening with "Label: " goes on under the words after the label, and a line opening
    with an arrow under the words after the arrow, wrapped or after a br."""
    body = ContentParser()
    body.feed(body_html)
    body.close()

    def visit(element: Element) -> None:
        for child in element.children:
            if isinstance(child, Element):
                visit(child)
        if element.tag != "li" or opens_with_callout(element):
            return
        end = next((at for at, child in enumerate(element.children)
                    if isinstance(child, Element) and child.tag in BLOCK_IN_ITEM), len(element.children))
        lines: list[list] = [[]]
        for child in element.children[:end]:
            if isinstance(child, Element) and child.tag == "br":
                lines.append([])
            else:
                lines[-1].append(child)
        label = label_of(lines[0])
        if label is None and not any(arrow_of(line) for line in lines):
            return
        if label is None:
            head = hang_lines(lines)
        else:
            head = [hang(label[0], hang_lines([label[1], *lines[1:]]), labelled=True)]
        element.children = [*head, *element.children[end:]]

    visit(body.root)
    return body.root.inner_html()


def contents_list(body_html: str, count: str | None) -> tuple[str, int | None]:
    # A contents item may end in a ul of unnumbered sub-items. Its own text goes into
    # span.entry and the item is marked has-sub, so skeleton.css can set the sub-list
    # under that text beside whatever number the skin draws. Sub-items make a list long,
    # and one with two or more outer items takes two columns when one column overflows,
    # which the page decides. count, from data-columns, names the count instead. Returns
    # the list and its column count, None when the page decides. The numbers come from a
    # CSS counter, which an ol's start attribute does not move, so a list continued on a
    # second contents page with start="3" has its counter set to begin there.
    body = ContentParser()
    body.feed(body_html)
    body.close()
    for listing in body.root.children:
        if not isinstance(listing, Element) or listing.tag != "ol" or "start" not in listing.attributes:
            continue
        start = listing.attributes["start"].strip()
        if not re.fullmatch(r"[1-9]\d*", start):
            raise ValueError(f'a contents <ol start> is a whole number from 1, not "{start}"')
        style = listing.attributes.get("style", "").strip().rstrip(";")
        listing.attributes["style"] = (f"{style}; " if style else "") + f"counter-reset: item {int(start) - 1}"
    items = [item for listing in body.root.children if isinstance(listing, Element) and listing.tag == "ol"
             for item in listing.children if isinstance(item, Element)]
    nested = []
    for item in items:
        lists = [index for index, child in enumerate(item.children)
                 if isinstance(child, Element) and child.tag in ("ul", "ol")]
        if not lists:
            continue
        at = lists[0]
        tail = item.children[at + 1:]
        if item.children[at].tag != "ul" or any(not isinstance(child, str) or child.strip() for child in tail):
            raise ValueError("a contents item takes one ul of sub-items after its own text")
        classes = item.attributes["class"].split() if "class" in item.attributes else []
        item.attributes["class"] = " ".join(["has-sub", *classes])
        item.children = [Element("span", {"class": "entry"}, item.children[:at]), item.children[at]]
        nested.append(item)
    columns = None if nested and len(items) > 1 else 1
    if count is not None:
        if not re.fullmatch(r"[1-9]", count.strip()):
            raise ValueError(f'a contents data-columns is a whole number from 1 to 9, not "{count.strip()}"')
        columns = int(count)
    if columns is None or columns > 1:
        # In a column the skin's one-line item would wrap piece by piece, so the text of
        # every item becomes one span.entry beside its number.
        for item in items:
            if all(item is not other for other in nested):
                item.children = [Element("span", {"class": "entry"}, item.children)]
    return body.root.inner_html(), columns


def outline_list(body_html: str, current: str | None, earlier: str | None) -> tuple[str, str]:
    # An outline page lists the talk's parts with the one about to begin marked. The first
    # outline page holds the ul of the parts, and a later one may hold nothing and repeat the
    # list of the outline page before it, so the parts are written once. current, from
    # data-current, names a part by its own text, its sub-items left out. Returns the page's
    # list, marked, and the list a later page repeats.
    body = ContentParser()
    body.feed(body_html)
    body.close()
    blocks = [child for child in body.root.children if isinstance(child, Element)]
    loose = [child for child in body.root.children if isinstance(child, str) and child.strip()]
    if blocks or loose:
        if len(blocks) != 1 or blocks[0].tag != "ul" or loose:
            raise ValueError("an outline page holds one ul of the parts, or nothing to repeat the list "
                             "of the outline page before it")
        source = blocks[0].to_html()
    elif earlier is None:
        raise ValueError("the first outline page holds the ul of the parts")
    else:
        source = earlier
    listing = ContentParser()
    listing.feed(source)
    listing.close()
    ul = next(child for child in listing.root.children if isinstance(child, Element))
    parts = {}
    for item in ul.children:
        if not isinstance(item, Element):
            continue
        lists = [index for index, child in enumerate(item.children) if isinstance(child, Element) and child.tag in ("ul", "ol")]
        if lists and (item.children[lists[0]].tag != "ul"
                      or any(not isinstance(child, str) or child.strip() for child in item.children[lists[0] + 1:])):
            raise ValueError("an outline part takes one ul of sub-items after its own text")
        own = Element("span", {}, item.children[:lists[0]] if lists else item.children)
        parts[" ".join(html.unescape(own.text()).split())] = item
    classes = ul.attributes["class"].split() if "class" in ul.attributes else []
    ul.attributes["class"] = " ".join(["outline", *classes])
    if current is not None:
        name = " ".join(current.split())
        if name not in parts:
            raise ValueError(f'outline data-current "{name}" names none of the parts: '
                             + ", ".join(f'"{part}"' for part in parts))
        item = parts[name]
        marked = item.attributes["class"].split() if "class" in item.attributes else []
        item.attributes["class"] = " ".join(["current", *marked])
    return ul.to_html(), source


def closing_line(body_html: str) -> str:
    # A closing page says its line where the cover has the title: the text of one p.label, or
    # "Thank you!" when the page holds nothing.
    body = ContentParser()
    body.feed(body_html)
    body.close()
    blocks = [child for child in body.root.children if isinstance(child, Element)]
    loose = [child for child in body.root.children if isinstance(child, str) and child.strip()]
    if not blocks and not loose:
        return "Thank you!"
    if (len(blocks) != 1 or loose or blocks[0].tag != "p"
            or blocks[0].attributes.get("class", "").split() != ["label"]):
        raise ValueError("a closing page holds nothing or one p.label with its line")
    return blocks[0].inner_html().strip()


def cover_page(skin: "Skin", classes: str, heading: str, subtitle_html: str, author: str,
               metadata_html: str, pageno: str, script: str) -> str:
    # The cover and the closing page are one layout: the band with the heading, then the
    # author and meta lines and the cover's chrome.
    return f'''    <section class="{classes}">
      <div class="band">{images(skin.slot("cover_band_ornament"), "band-ornament")}{images(skin.slot("cover_band_left"), "band-left")}
        <h1>{heading}</h1>
        {subtitle_html}{images(skin.slot("cover_band_right"), "band-right")}
      </div>
      <div class="who">{author}</div>
      <div class="aff">{metadata_html}</div>
      {stack(skin.slot("cover_bottom_left"), "cover-bottom-left")}
      <footer class="bbar"><span class="pageno">{pageno}</span>{label_html(skin.label("cover_footer_label"))}</footer>
    </section>{script}'''


def classes_of(node: Element) -> list[str]:
    return node.attributes.get("class", "").split()


FOOTNOTE_CLASS = re.compile(r'class="[^"]*\b(?:footnote|fn)\b')
FOOTNOTE_MARK = re.compile(r'<sup class="(?:[^"]* )?fn(?: [^"]*)?"[^>]*>(.*?)</sup>', re.S)


def mark_of(inner_html: str) -> str:
    """A footnote mark as the reader sees it, whatever markup and entities spell it."""
    return html.unescape(re.sub(r"<[^>]+>", "", inner_html)).strip()


def is_footnote(node: Element | str) -> bool:
    return isinstance(node, Element) and node.tag == "p" and "footnote" in classes_of(node)


def stack_footnotes(node: Element) -> bool:
    """The footnotes at the end of the body or of a column put in one box where there are several,
    so that they start at one left edge, and whether any were."""
    stacked = [stack_footnotes(child) for child in node.children if isinstance(child, Element)]
    at = [index for index, child in enumerate(node.children) if is_footnote(child)]
    if len(at) > 1:
        node.children[at[0]:at[-1] + 1] = [Element("div", {"class": "footnotes"}, node.children[at[0]:at[-1] + 1])]
    return len(at) > 1 or any(stacked)


def check_footnotes(root: Element, left_out: set[int], page_html: str, title: str) -> None:
    """A body page's footnotes against their marks. A footnote is a p.footnote that opens with
    its mark, a sup.fn. Footnotes are the last blocks of the body or of a column of two that is
    no card; the same sup.fn marks the words one is about, anywhere on the page. Each mark has
    one footnote and each footnote a mark, or the build stops, naming the page. *root* is the
    page's content under its lead, *left_out* the blocks taken out of it, its takeaway, and
    *page_html* the page's content whole."""
    page = f'on the page "{title}"'
    notes: list[str] = []

    def walk(node: Element, parent: Element | None) -> None:
        children = [child for child in node.children if isinstance(child, Element) and id(child) not in left_out]
        for at, child in enumerate(children):
            if is_footnote(child):
                in_column = (node.tag == "div" and "card" not in classes_of(node)
                             and parent is not None and "two" in classes_of(parent))
                if not (node is root or in_column) or not all(is_footnote(later) for later in children[at:]):
                    raise ValueError("a p.footnote stands outside any card, among the last blocks of the body "
                                     f"or of a column of two, {page}")
                opening = next((part for part in child.children if not (isinstance(part, str) and part.strip() == "")), None)
                if not isinstance(opening, Element) or opening.tag != "sup" or "fn" not in classes_of(opening):
                    raise ValueError(f'a p.footnote opens with its mark, as <sup class="fn">*</sup>, {page}')
                notes.append(mark_of(opening.inner_html()))
            else:
                walk(child, node)

    walk(root, None)
    marks = [mark_of(found) for found in FOOTNOTE_MARK.findall(page_html)]
    for note in notes:
        marks.remove(note)
    if len(set(notes)) != len(notes):
        raise ValueError(f"two footnotes share a mark {page}")
    if set(notes) != set(marks):
        lone = sorted(set(marks) - set(notes))
        unmarked = sorted(set(notes) - set(marks))
        said = ([f"the mark {', '.join(lone)} has no footnote"] if lone else []) + (
            [f"the footnote {', '.join(unmarked)} marks nothing"] if unmarked else [])
        raise ValueError(f"{' and '.join(said)} {page}")



def check_figures(root: Element, title: str) -> None:
    """A body page's captioned figures. A figure holds one picture, an img or an svg, with its
    figcaption after it, and a figcaption stands nowhere else, or the build stops, naming the
    page. An svg whose HTML the builder lifted stands in its wrapper, div.svg-html."""
    page = f'on the page "{title}"'

    def walk(node: Element) -> None:
        for child in node.children:
            if not isinstance(child, Element):
                continue
            if child.tag == "figcaption" and node.tag != "figure":
                raise ValueError(f"a figcaption stands in a figure, under its picture, {page}")
            if child.tag == "figure":
                held = [part for part in child.children if isinstance(part, Element)]
                picture = len(held) == 2 and (held[0].tag in ("img", "svg") or "svg-html" in classes_of(held[0]))
                if not (picture and held[1].tag == "figcaption"):
                    raise ValueError(f"a figure holds one img or svg and then its figcaption, {page}")
                continue
            walk(child)

    walk(root)

def build(content_path: Path, out_path: Path, skin_dir: Path) -> None:
    content = parse_template_content(content_path)
    skin = Skin(skin_dir)
    # An appendix is opened when a question calls for it, so the pages an audience is
    # told to expect stop before it. The section carrying data-appendix opens it and the
    # rest of the deck belongs to it; those pages count as A1, A2 and so on, since a page
    # after the total ("16 / 15") reads as a mistake and a page with no number at all
    # leaves the speaker no way to say which one to open.
    appendix_at = next((index for index, section in enumerate(content.sections)
                        if "data-appendix" in section.attributes), None)
    page_count = (len(content.sections) if appendix_at is None else appendix_at) + 1
    appendix_count = 0 if appendix_at is None else len(content.sections) - appendix_at
    metadata_html = "<br>\n        ".join(content.metadata)

    subtitle_html = f'<div class="sub">{content.subtitle}</div>' if content.subtitle else ""
    cover_class = "page cover has-sub" if content.subtitle else "page cover"
    pages = [cover_page(skin, cover_class, content.title, subtitle_html, content.author, metadata_html,
                        f"1 / {page_count}", script_block(content.cover_script_html))]
    # The closing page ends the talk, so it is the last page the audience is told to expect.
    closings = [index for index, section in enumerate(content.sections) if section.layout == "closing"]
    talk_end = len(content.sections) if appendix_at is None else appendix_at
    if len(closings) > 1 or (closings and closings[0] != talk_end - 1):
        raise ValueError("a deck takes one closing page, as the last page before any appendix")
    outline_source = None

    footer_label = skin.label("footer_label")
    # A citation is numbered on the page that shows it and listed in that page's line.
    numbers: dict[str, int] = {}
    misplaced = "a <cite> belongs in the content of a body page, not in a script or another page kind"
    stray = "a footnote and its mark belong in the content of a body page, not in a script or another page kind"
    if FOOTNOTE_CLASS.search(content.cover_script_html):
        raise ValueError(stray)
    if "<cite" in content.cover_script_html:
        raise ValueError(misplaced)
    for page_number, section in enumerate(content.sections, 2):
        if "<cite" in section.script_html or (section.layout != "body" and "<cite" in section.body_html):
            raise ValueError(misplaced)
        if FOOTNOTE_CLASS.search(section.script_html) or (section.layout != "body" and FOOTNOTE_CLASS.search(section.body_html)):
            raise ValueError(stray)
        check_svg_math(section.body_html)
        script = script_block(section.script_html)
        in_appendix = appendix_at is not None and page_number - 2 >= appendix_at
        counted = (f"A{page_number - 2 - appendix_at + 1} / A{appendix_count}" if in_appendix
                   else f"{page_number} / {page_count}")
        pageno = f'<span class="pageno">{counted}</span>'
        if section.layout == "closing":
            pages.append(cover_page(skin, "page cover closing", closing_line(section.body_html), "",
                                    content.author, metadata_html, counted, script))
            continue
        source_html = section.body_html
        if section.layout == "outline":
            source_html, outline_source = outline_list(section.body_html, section.attributes.get("data-current"),
                                                       outline_source)
        if section.layout in ("contents", "divider"):
            footer = f'<footer class="bbar">{pageno}</footer>'
            art = images(skin.slot("full_art"), "full-art")
            bottom = stack(skin.slot("full_bottom_left"), "page-bottom-left")
            kind = section.layout
            if section.layout == "contents":
                heading = f"<h2>{section.title}</h2>\n        <div class=\"rule\"></div>" if section.title else ""
                listing, columns = contents_list(section.body_html, section.attributes.get("data-columns"))
                classes, style = ["wide"], []
                # data-scale sizes the list, numbers and sub-items included, in any skin.
                if "data-scale" in section.attributes:
                    scale = section.attributes["data-scale"].strip()
                    if not re.fullmatch(r"\d*\.?\d+", scale) or float(scale) == 0:
                        raise ValueError(f'a contents data-scale is a positive number such as "0.8", not "{scale}"')
                    classes.append("scaled")
                    style.append(f"--contents-scale: {scale}")
                    listing = f'<div class="list">{listing}</div>'
                fit = ""
                if columns is None:
                    style.append("--contents-columns: 2")
                    fit = " data-contents-fit"
                elif columns > 1:
                    classes.append("columns")
                    style.append(f"--contents-columns: {columns}")
                    kind = "contents columns"
                styled = f' style="{"; ".join(style)}"' if style else ""
                inner = f'''      <div class="{" ".join(classes)}" data-layout-guard{fit}{styled}>
        {heading}
{listing}
      </div>'''
            else:
                body_html = section.body_html
                shot = ""
                match = re.search(r'<img class="shot"[^>]*>', body_html)
                if match is not None:
                    shot = f"\n        {match.group(0)}"
                    body_html = body_html.replace(match.group(0), "")
                number = section.attributes.get("data-no", "").strip()
                number_html = f'<span class="no">{number}</span>' if number else ""
                cap_class = "cap numbered" if number else "cap"
                inner = f'''      <div class="wide" data-layout-guard>
        <div class="{cap_class}">{number_html}
{body_html.strip()}
        </div>{shot}
      </div>'''
            pages.append(f'''    <section class="page {kind}">
      <div class="page-ground"></div>{art}
{inner}
      {bottom}
      {footer}
    </section>{script}''')
            continue

        # Opening and closing summaries bound the body; only the content between them
        # shares the remaining height. The closing summary uses the skin's lead styling.
        content_html, cited = prepare_body(hang_items(source_html), content.references, numbers, content.lang, FAMILIES)
        # Comments before the lead, such as the skeleton's note on it, do not hide it.
        lead = re.match(r'\s*(?:<!--.*?-->\s*)*<p class="lead">.*?</p>', content_html, re.S)
        opening = lead.group(0).strip() if lead is not None else ""
        rest = content_html[lead.end():] if lead is not None else content_html
        body = ContentParser()
        body.feed(rest)
        body.close()
        blocks = [child for child in body.root.children if isinstance(child, Element)]
        takeaways = [child for child in blocks
                     if "class" in child.attributes and "takeaway" in child.attributes["class"].split()]
        takeaway, left_out = "", {id(one) for one in takeaways}
        if takeaways:
            if len(takeaways) != 1 or takeaways[0] is not blocks[-1] or takeaways[0].tag != "p":
                raise ValueError("a body takeaway must be one final p.takeaway")
            closing = takeaways[0]
            classes = closing.attributes["class"].split()
            if "lead" not in classes:
                classes.insert(0, "lead")
            closing.attributes["class"] = " ".join(classes)
            takeaway = closing.to_html()
            rest = body.root.inner_html(left_out)
        check_footnotes(body.root, left_out, content_html, section.title)
        check_figures(body.root, section.title)
        if stack_footnotes(body.root):
            rest = body.root.inner_html(left_out)
        refs = ""
        if cited:
            entries = "".join(f"<span>[{numbers[key]}] {content.references[key]}</span>" for key in cited)
            refs = f'\n<p class="refs">{entries}</p>'
        footer = f'<footer class="bbar">{pageno}{label_html(footer_label)}</footer>'
        pages.append(f'''    <section class="page">
      <header class="tbar" data-layout-bar><h2>{section.title}</h2>{images(skin.slot("tbar_logo"), "tbar-logo")}</header>
      <div class="body" data-layout-guard>
{opening}
        <div class="rest">
{rest.strip()}
        </div>
{takeaway}{refs}
      </div>
      {stack(skin.slot("page_bottom_left"), "page-bottom-left")}
      {footer}
    </section>{script}''')

    body_html = chr(10).join(pages)
    assets = document_assets(body_html, content.lang)
    notes = NOTES_SPREAD_SCRIPT if re.search(r'<ul class="[^"]*\bnotes\b', body_html) else ""
    hangs = HANG_ALIGN_SCRIPT if 'class="hang labelled"' in body_html else ""
    labels = TABLE_LABELS_SCRIPT if "<table" in body_html else ""
    document = f'''<!doctype html>
<html lang="{content.lang}">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <title>{content.title}</title>
  {skin.head_extra()}
  <style>
{COMPONENTS.read_text(encoding="utf-8")}
{SKELETON.read_text(encoding="utf-8")}
/* ---- skin: {skin_dir.name} ---- */
{skin.css}
  </style>{assets[0]}
</head>
<body{f' data-tables="{content.tables}"' if content.tables else ""}>
  <main class="pages">

{body_html}

  </main>{assets[1]}{CONTENTS_FIT_SCRIPT if "data-contents-fit" in body_html else ""}{labels}{notes}{hangs}
{FIT_SCRIPT}
</body>
</html>
'''
    # Two builds run concurrently: the watcher's on a content save, and a by-hand one. A
    # plain write truncates first, so the other build's stat read 0KB off a file that was
    # complete a moment later. The swap is atomic and the report counts what was written,
    # not what a stat happens to catch. On Windows it waits for a moment while the server
    # reads the file it replaces (shared_file). The document is written as made, its newlines
    # unchanged on Windows too, so the size reported is the size of the file.
    staging = out_path.with_name(out_path.name + ".building")
    staging.write_text(document, encoding="utf-8", newline="")
    shared_file.replace(staging, out_path)
    scripts = sum(1 for section in content.sections if section.script_html) + bool(content.cover_script_html)
    print(f"{out_path}: cover + {len(content.sections)} slides, {scripts} scripts, "
          f"{len(document.encode('utf-8')) // 1024}KB")


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(prog="python -m html_mcp_web.slides", description=__doc__.split("\n\n")[0])
    parser.add_argument("content", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument("--skin", type=Path, required=True, help="skin directory holding skin.css")
    args = parser.parse_args(argv)
    if not (args.skin / "skin.css").is_file():
        sys.exit(f"skin has no skin.css: {args.skin}")
    build(args.content, args.output, args.skin)


if __name__ == "__main__":
    main()
