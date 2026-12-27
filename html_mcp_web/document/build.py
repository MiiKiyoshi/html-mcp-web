"""Compile content.html into a one-column A4 document with a document skin.

The content's blocks are the document: each keeps its place in the order the content
gives, and the builder writes no text of its own among them, no number, label, title
block or heading. The header and the footer stand on every page. The report's script at
the end of the document pours the blocks one column a page.
"""

import html
import re
import uuid
from pathlib import Path

from ..kits import COMPONENTS, descendants, document_assets, inline_woff2, prepare_body
from ..shared import shared_file
from ..report.build import FAMILIES, PAGINATE_SCRIPT, POUR_HYPHENS, set_pages
from ..template_content import DocumentContent, Look, parse_document_content


HERE = Path(__file__).parent
SKELETON = HERE / "skeleton.css"
# The look of an imported document's locked items, fields, tabs and labels.
RECEIVED = HERE / "received.css"


def build(content_path: Path, output_path: Path, skin_dir: Path) -> None:
    from .deck import build_deck, is_deck

    if is_deck(content_path):
        return build_deck(content_path, output_path, skin_dir)
    # An import is compared with what the import wrote before anything else is read, so a
    # mistake in it is named as the import's.
    diff = _received_diff(content_path)
    imported = diff is not None
    look = _made_look(content_path) if imported else ""
    content = parse_document_content(content_path, imported=imported)
    lang = content.lang
    if imported:
        _mark_received(content, diff)
        _draw_captions(content)
        _lay_tables(content)
    # The pour keeps every part of a block it cuts under the block's own number.
    for index, block in enumerate(content.blocks):
        block.attributes["data-block"] = str(index)
    flow_html = "\n".join(_with_break(block, _prepare(block.to_html(), lang)) if look else _prepare(block.to_html(), lang)
                          for block in content.blocks)
    # A header or footer is copied onto every page, where the pour writes the page's number.
    parts = {}
    for name, part in (("page-header", content.header), ("page-footer", content.footer)):
        if part is None:
            continue
        for node in descendants(part):
            if look and node.attributes.get("data-locked") == "page number":
                node.attributes["class"] = "page-number"
            if node.tag == "span" and "page-number" in node.attributes.get("class", "").split():
                node.children = []
        parts[name] = _prepare(part.inner_html(), lang)
    templates = "".join(f'\n  <template id="{name}">{inner}</template>' for name, inner in parts.items())

    # The skin is read last, so it restates what it changes of the frame.
    css = (COMPONENTS.read_text(encoding="utf-8") + "\n" + SKELETON.read_text(encoding="utf-8") + "\n"
           + inline_woff2((skin_dir / "skin.css").read_text(encoding="utf-8"), skin_dir / "fonts"))
    if imported:
        css += "\n" + RECEIVED.read_text(encoding="utf-8") + _look_style(content.look) + look
    # A header in Korean needs its letters in the CJK subset too. A received text holds no
    # math: its dollar signs are the sender's.
    assets = document_assets(flow_html + "".join(parts.values()) + look, lang, math=not imported)
    # A pour file of this build's own: the review server and the command line may build one
    # artifact at once, and each removes its pour file when done.
    poured = output_path.with_name(f".{output_path.name}.{uuid.uuid4().hex[:12]}.pour.html")
    poured.write_text(f'''<!doctype html>
<html lang="{lang}">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <title>{html.escape(content.title, quote=False)}</title>
  <style>
{css}
  </style>{_page_style(content.page)}{assets[0]}
  <style data-pour>[data-hyphenated] {{ hyphens: manual !important; }}</style>
</head>
<body{f' data-tables="{content.tables}"' if content.tables else ""}>
  <main class="pages"></main>{templates}
  <div id="report-flow" data-columns="1">
{flow_html}
  </div>{assets[1]}{POUR_HYPHENS}
{PAGINATE_SCRIPT}
</body>
</html>
''', encoding="utf-8")
    try:
        # Written beside its place and moved into it, as the deck is, so the page's server
        # never reads a file a build has begun and not finished.
        staging = output_path.with_name(output_path.name + ".building")
        staging.write_text(set_pages(poured), encoding="utf-8", newline="")
        shared_file.replace(staging, output_path)
    finally:
        poured.unlink()
    print(f"{output_path}: {len(content.blocks)} blocks")


def _received_diff(content_path: Path):
    """For an import (a record of one, received.json, beside the content), the content compared
    with what the import wrote; None for a new document. The received file must still be the
    one the record names, and a change the export cannot write stops the build, which the agent
    sees before the owner presses Export."""
    from ..received.record import RECORD

    folder = content_path.parent
    if not (folder / RECORD).exists():
        return None
    from ..received.diff import compare
    from ..received.record import check_received, read_record

    record = read_record(folder)
    check_received(folder, record)
    if record.mode == "native":
        # Made from the file as it is now, which nobody edits here: all of it is the file's own.
        content = content_path.read_text(encoding="utf-8")
        return compare(content, content)
    diff = compare(content_path.read_text(encoding="utf-8"), record.content, record.headings)
    if diff.errors:
        raise ValueError("\n".join(diff.errors))
    return diff


def _mark_received(content: DocumentContent, diff) -> None:
    """Mark data-received what is left as received, which the layout check leaves alone: each
    block, locked item and field, and in a paragraph the agent changed each run the edit did
    not reach, so a filled field or typed text is judged alone, never the sender's sentences
    around it. Each edited locked item is marked data-locked-edited, which the check reports."""
    for part in [*content.blocks, content.header, content.footer]:
        if part is None:
            continue
        for node in [part, *descendants(part)]:
            src = node.attributes.get("data-src")
            if (src in diff.unchanged or src in diff.kept_items
                    or node.attributes.get("data-run") in diff.received_runs):
                node.attributes["data-received"] = ""
            if src in diff.locked_edited and "data-locked" in node.attributes:
                node.attributes["data-locked-edited"] = ""


def _draw_captions(content: DocumentContent) -> None:
    """Draw a Hangul check button's caption (data-caption) beside its box, as Hangul does: the
    sender's text, which the layout check leaves alone."""
    from ..template_content import Element

    for part in [*content.blocks, content.header, content.footer]:
        if part is None:
            continue
        for node in [part, *descendants(part)]:
            if not any(isinstance(child, Element) and child.tag == "input" and child.attributes.get("data-caption")
                       for child in node.children):
                continue
            children = []
            for child in node.children:
                children.append(child)
                if isinstance(child, Element) and child.tag == "input" and child.attributes.get("data-caption"):
                    children.append(Element("span", {"class": "checkbox-caption", "data-received": ""},
                                            [html.escape(child.attributes["data-caption"], quote=False)]))
            node.children = children


def _lay_tables(content: DocumentContent) -> None:
    """Give a table that names its columns' widths (data-cols, in mm) those columns, no wider together
    than the place it stands in."""
    from ..template_content import Element

    for part in [*content.blocks, content.header, content.footer]:
        for node in [part, *descendants(part)] if part is not None else []:
            if node.tag != "table" or "data-cols" not in node.attributes:
                continue
            widths = [float(width) for width in node.attributes["data-cols"].split()]
            total = sum(widths)
            node.attributes["style"] = f"width: {total:g}mm; max-width: 100%"
            node.children.insert(0, Element("colgroup", {}, [
                Element("col", {"style": f"width: {width / total:.4%}"}, []) for width in widths]))


def _look_style(look: Look | None) -> str:
    """The received document's defaults in place of the skeleton's, for the whole document (a
    paragraph the agent edited keeps its neighbours' look): its family and size, its line pitch
    as a ratio (so a larger run's line grows, as Word's and Hangul's do), its space before and
    after a paragraph in place of the 6pt between blocks, its alignment, and the same size and
    pitch in tables and in the header and footer. Space after is padding, so it adds to the
    next paragraph's space before as in the received file instead of merging with it; a
    column's last block takes none, so the pour, which fits the block it has just placed last,
    does not count it at the foot."""
    if look is None:
        return ""

    def pt(value: float) -> str:
        return format(round(value, 2), "g") + "pt"

    family = "var(--serif)" if look.family == "serif" else "var(--sans)"
    size, pitch = pt(look.size), format(round(look.pitch, 2), "g")
    blocks = ":is(p, ul, ol, div, pre, table, figure)"
    return f"""
/* The received document's own defaults (data-look). */
:root, html:lang(ko) {{ --size: {size}; --pitch: {pitch}; font-family: {family}; }}
{blocks} + {blocks} {{ margin-top: 0; }}
p, {blocks} + p {{ margin-top: {pt(look.before)}; margin-bottom: 0; padding-bottom: {pt(look.after)}; text-align: {look.align}; }}
.column > :last-child {{ padding-bottom: 0 !important; }}
table {{ font-size: {size}; }}
th, td, .page-header, .page-footer {{ line-height: {pitch}; }}
.page-header, .page-footer {{ font-family: {family}; font-size: {size}; }}
"""


def _made_look(content_path: Path) -> str:
    """The rules of a file edited in place, which the projection writes as the content's <style>: the page's
    look of one made from a page (native/faces.py), a Hangul file's tables (received/hwpx_tables.py);
    nothing for any other import."""
    from ..received.record import read_record

    if read_record(content_path.parent).mode != "native":
        return ""
    style = re.search(r"<style>\n(.*?)</style>\n</head>", content_path.read_text(encoding="utf-8"), re.S)
    return "" if style is None else "\n" + style[1]


def _with_break(block, markup: str) -> str:
    """The *markup* of a paragraph of a file made from a page, with the page ended where its page break is:
    before the paragraph, or after one whose words come first or that holds the break alone."""
    broken = re.search(r'<span data-src="([^"]*)" data-locked="page break"[^>]*></span>(.*)', markup, re.S)
    if broken is None or block.tag != "p":
        return markup
    end = '<hr class="page-break">'
    first = broken[1] == html.escape(block.attributes["data-src"], quote=True) or re.search(r">[^<\s]", broken[2])
    return f"{end}\n{markup}" if first else f"{markup}\n{end}"


def _page_style(page: tuple[float, ...] | None) -> str:
    """The page of an imported document: its size, margins and header and footer distances,
    which the review page's own sheet (artifact.css) and its print rule take too."""
    if page is None:
        return ""

    def mm(value: float) -> str:
        return format(round(value, 2), "g") + "mm"

    width, height, top, right, bottom, left, header, footer = page
    text, tall = mm(width - left - right), mm(height - top - bottom)
    width, height, top, left, header, footer = map(mm, (width, height, top, left, header, footer))
    return f'''
  <style data-page>
html[data-html-mcp-layout="document"] {{ --html-mcp-page-width: {width}; --html-mcp-page-height: {height}; --html-mcp-print-width: {width}; --html-mcp-print-height: {height}; }}
main.pages section.page {{ width: {width}; height: {height}; }}
#report-flow {{ width: {text}; }}
.page-header, .page-footer {{ left: {left}; width: {text}; }}
.page-header {{ top: {header}; }}
.page-footer {{ bottom: {footer}; }}
.page-body {{ left: {left}; top: {top}; width: {text}; height: {tall}; }}
@page {{ size: {width} {height}; }}
  </style>'''


def _prepare(part_html: str, lang: str) -> str:
    return prepare_body(part_html, {}, {}, lang, FAMILIES)[0]
