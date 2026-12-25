"""Compile a received deck's content.html into its document.

Its pages are made already (html_mcp_web/received/pptx_import.py): each is one slide, drawn or in
words, with its notes under it. Nothing is poured, so no browser runs, and nothing is compared with
the received file, because a deck is never edited in its pages.
"""
from __future__ import annotations

import html
import re
from pathlib import Path

from ..config import write_bytes_atomically
from ..kits import document_assets, inline_woff2
from ..template_content import read_page
from .build import SKELETON, _page_style

DECK = Path(__file__).parent / "deck.css"
#: content.html as the importer writes it (importer._content).
_CONTENT = re.compile(
    r'<title>(?P<title>.*?)</title>\n(?P<style><style>\n.*?\n</style>\n)?</head>\n'
    r'<body data-lang="(?P<lang>ko|en)" data-page="(?P<page>[^"]*)"[^>]*>\n(?P<pages>.*)\n</body>', re.S)


def is_deck(content_path: Path) -> bool:
    from ..received.record import RECORD, read_record

    return (content_path.parent / RECORD).exists() and read_record(content_path.parent).format == "pptx"


def build_deck(content_path: Path, output_path: Path, skin_dir: Path) -> None:
    content = _CONTENT.search(content_path.read_text(encoding="utf-8"))
    if content is None:
        raise ValueError(f"{content_path} is not the content file a deck's import writes; import the file again")
    lang, pages = content["lang"], content["pages"]
    # A drawing brings its own faces; the notes and the words of a slide not drawn are set in the page's.
    words = re.sub(r"<svg\b.*?</svg>(?=</section>)", "", pages, flags=re.S)
    head, foot = document_assets(words, lang, math=False)
    css = (SKELETON.read_text(encoding="utf-8") + "\n"
           + inline_woff2((skin_dir / "skin.css").read_text(encoding="utf-8"), skin_dir / "fonts") + "\n"
           + DECK.read_text(encoding="utf-8"))
    write_bytes_atomically(output_path, f'''<!doctype html>
<html lang="{lang}">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <title>{content["title"]}</title>
  <style>
{css}
  </style>{_page_style(read_page(html.unescape(content["page"])))}{head}
{content["style"] or ""}</head>
<body>
{pages}{foot}
</body>
</html>
'''.encode("utf-8"))
    print(f"{output_path}: {pages.count('<section ')} slides")
