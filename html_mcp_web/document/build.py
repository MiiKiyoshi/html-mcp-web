"""Compile content.html into a one-column A4 document with a document skin.

The content's blocks are the document: each keeps its place in the order the content
gives, and the builder writes no text of its own among them, no number, label, title
block or heading. The header and the footer stand on every page. The report's script at
the end of the document pours the blocks one column a page.
"""

import html
from pathlib import Path

from ..kits import COMPONENTS, descendants, document_assets, inline_woff2, prepare_body
from ..shared import shared_file
from ..report.build import FAMILIES, PAGINATE_SCRIPT, POUR_HYPHENS, set_pages
from ..template_content import parse_document_content


HERE = Path(__file__).parent
SKELETON = HERE / "skeleton.css"


def build(content_path: Path, output_path: Path, skin_dir: Path) -> None:
    content = parse_document_content(content_path)
    lang = content.lang
    # The pour keeps every part of a block it cuts under the block's own number.
    for index, block in enumerate(content.blocks):
        block.attributes["data-block"] = str(index)
    flow_html = "\n".join(_prepare(block.to_html(), lang) for block in content.blocks)
    # A header or footer is copied onto every page, where the pour writes the page's number.
    parts = {}
    for name, part in (("page-header", content.header), ("page-footer", content.footer)):
        if part is None:
            continue
        for node in descendants(part):
            if node.tag == "span" and "page-number" in node.attributes.get("class", "").split():
                node.children = []
        parts[name] = _prepare(part.inner_html(), lang)
    templates = "".join(f'\n  <template id="{name}">{inner}</template>' for name, inner in parts.items())

    # The skin is read last, so it restates what it changes of the frame.
    css = (COMPONENTS.read_text(encoding="utf-8") + "\n" + SKELETON.read_text(encoding="utf-8") + "\n"
           + inline_woff2((skin_dir / "skin.css").read_text(encoding="utf-8"), skin_dir / "fonts"))
    # A header in Korean needs its letters in the CJK subset too.
    assets = document_assets(flow_html + "".join(parts.values()), lang)
    poured = output_path.with_name(f".{output_path.name}.pour.html")
    poured.write_text(f'''<!doctype html>
<html lang="{lang}">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <title>{html.escape(content.title, quote=False)}</title>
  <style>
{css}
  </style>{assets[0]}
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


def _prepare(part_html: str, lang: str) -> str:
    return prepare_body(part_html, {}, {}, lang, FAMILIES)[0]
