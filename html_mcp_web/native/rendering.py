"""The blocks of an agent's insert_blocks, insert_picture and replace_picture, as the document kit
draws them: one page is built of the batch's html with the artifact's template, on the page the file
has at that place, served to Chrome alone, read and written by the kit's own exporter, as Export Word and Export
Hangul do. The file it gives is the fragment received/insert.py takes the blocks from."""
from __future__ import annotations

import html
import os
import re
import shutil
import subprocess
import sys
import tempfile
from collections.abc import Callable
from pathlib import Path
from typing import Any, ContextManager

from lxml import etree

from html_mcp_web.kits import has_math
from html_mcp_web.native.blocks import OPERATIONS
from html_mcp_web.received.package import ReceivedFileError, parse_xml
from html_mcp_web.template_content import ContentParser

SVG = "http://www.w3.org/2000/svg"
_PICTURES = (".svg", ".png", ".jpg", ".jpeg", ".gif")
BUILD_SECONDS = 120.0


def render(ops: list[dict], data: bytes, fmt: str, *, template: Path, content: Path, project_dir: Path,
           served: Callable[[Path], ContextManager[tuple[str, tuple[str, ...]]]]) -> bytes:
    """The fragment of the operations *ops*, as blocks.py takes them, for the file *data*. *template*: the
    document template's folder; *content*: the page the file has or was made from, whose language and tables
    hold; *served*: own.py's served(), which gives a built page an address."""
    from html_mcp_web.document.model import PageBreak, Paragraph, read_document
    from html_mcp_web.received.insert import MARK, frame

    groups, places = {}, set()
    for number, op in enumerate(ops):
        if op["op"] in OPERATIONS:
            groups[number] = _html(number, op, project_dir)
            if op["op"] != "replace_picture":  # which keeps its size, whatever the page
                places.add(op["after"])
    frames = {frame(data, place) for place in places or {"start"}}
    if len(frames) > 1:
        raise ReceivedFileError("the new blocks go on pages of different sizes; send those of each page size in a batch of "
                                "their own; nothing was written")
    marks = [f"{MARK}{number}" for number in (*groups, len(ops))]
    body = "\n".join(f"<p>{mark}</p>\n{inner}" for mark, inner in zip(marks, [*groups.values(), ""]))
    with tempfile.TemporaryDirectory(prefix="html_mcp_blocks_") as folder:
        work = Path(folder)
        page = _built(work, body, *frames, template, content, project_dir)
        try:
            with served(page) as (address, folders):
                model = read_document(address, project_dir, folders)
        except (OSError, ValueError) as error:  # an image that is not the project's
            raise ReceivedFileError(f"{error}; nothing was written") from None
        said = [block.runs[0].text if isinstance(block, Paragraph) and block.runs else "" for block in model.blocks]
        at = [index for index, words in enumerate(said) if words.startswith(MARK)]
        if [said[index] for index in at] != marks or at[0] != 0 or at[-1] != len(said) - 1:
            raise ReceivedFileError("the html does not stand as blocks of its own; nothing was written")
        for number, start, end in zip(groups, at, at[1:]):
            where = f"op {number + 1} ({ops[number]['op']})"
            if end == start + 1:
                raise ReceivedFileError(f"{where}: its html holds nothing to write; nothing was written")
            if isinstance(model.blocks[end - 1], PageBreak):
                raise ReceivedFileError(f"{where}: a page break needs a block after it in the html; nothing was written")
        model.blocks.append(Paragraph([]))
        out = work / f"blocks.{fmt}"
        if fmt == "docx":
            from html_mcp_web.docx_export import write_docx as write
        else:
            from html_mcp_web.hwpx_export import write_hwpx as write
        if notes := write(model, out).get("notes"):
            raise ReceivedFileError(f"{'; '.join(notes)}; nothing was written")
        return out.read_bytes()


def _html(number: int, op: dict[str, Any], project_dir: Path) -> str:
    """What the operation draws, as content of the document kit."""
    if op["op"] == "insert_blocks":
        inner = op["html"]
        if re.search(r"<(header|footer|body|html|title)\b", inner, re.I):
            raise ReceivedFileError(f"op {number + 1} (insert_blocks): the html holds blocks alone, no page, header or footer; "
                                    "nothing was written")
        return inner
    path, caption = op["path"], op.get("caption")
    width = f"{op['width']:g}mm" if "width" in op else "100%"
    where = f"op {number + 1} ({op['op']})"
    if Path(path).suffix.lower() not in _PICTURES or re.search(r"[#?%]|^[a-z]+:", path, re.I):
        raise ReceivedFileError(f"{where}: path must name an svg, png, jpg or gif file of the project; nothing was written")
    file = (project_dir / path).resolve()
    if not file.is_relative_to(project_dir.resolve()) or not file.is_file():
        raise ReceivedFileError(f"{where}: {path!r} is not a file inside the project; nothing was written")
    drawing = _inherits(file) if file.suffix.lower() == ".svg" else None
    if drawing is not None:
        drawing.set("style", f"width: {width}; height: auto")
        for name in ("width", "height"):
            drawing.attrib.pop(name, None)
        image = etree.tostring(drawing, encoding="unicode", with_tail=False)
    else:
        image = f'<img src="{html.escape(path)}" alt="" style="width: {width}">'
    under = f"<figcaption>{html.escape(caption)}</figcaption>" if caption else ""
    return f"<figure>{image}{under}</figure>"


def _inherits(file: Path) -> etree._Element | None:
    """The drawing *file* when its words are to be set in the type of the page it stands on: an <img> has none of it."""
    try:
        root = parse_xml(file.read_bytes(), file.name)
    except ReceivedFileError:
        return None
    words = "".join("".join(one.itertext()) for one in root.iter(f"{{{SVG}}}text"))
    named = "".join([*(style.text or "" for style in root.iter(f"{{{SVG}}}style")),
                     *(name for one in root.iter(etree.Element) for name in (*one.attrib, one.get("style", "")))])
    if root.tag != f"{{{SVG}}}svg" or root.prefix is not None or root.get("viewBox") is None or not words.strip() \
            or "font-family" in named or has_math(words) or next(root.iter(f"{{{SVG}}}script"), None) is not None:
        return None
    return root


def _built(work: Path, body: str, frame: str, template: Path, content: Path, project_dir: Path) -> Path:
    """The page built of *body* on a page of *frame* (data-page's eight lengths), which reads its pictures
    from the project."""
    from html_mcp_web.document.build import _page_style
    from html_mcp_web.template_content import _elements, read_page

    parser = ContentParser()
    parser.feed(content.read_text(encoding="utf-8"))
    parser.close()
    kept = "".join(f' {name}="{html.escape(value)}"' for one in _elements(parser.root, "body")[:1]
                   for name, value in one.attributes.items() if name in ("data-lang", "data-tables"))
    skin, source, page = work / "template", work / "content.html", work / "document.html"
    shutil.copytree(template, skin)
    with (skin / "skin.css").open("a", encoding="utf-8") as css:
        css.write(re.sub(r"</?style[^>]*>", "", _page_style(read_page(frame))))
    source.write_text(f'<!doctype html>\n<meta charset="utf-8">\n<title>Blocks</title>\n<body{kept}>\n{body}\n</body>\n', "utf-8")
    try:
        result = subprocess.run([sys.executable, "-X", "utf8", str(skin / "build.py"), str(source), str(page)],
                                stdin=subprocess.DEVNULL, capture_output=True, encoding="utf-8", errors="replace",
                                timeout=BUILD_SECONDS, env={**os.environ, "HTML_MCP_PROJECT": str(project_dir),
                                                     "HTML_MCP_KEEP_TO_PROJECT": "1"})
    except subprocess.TimeoutExpired:
        raise ReceivedFileError(f"building the html took longer than {BUILD_SECONDS:g} s; nothing was written") from None
    if result.returncode:
        said = re.sub(r"^[\w.]+: ", "", (result.stderr or result.stdout).strip().rpartition("\n")[2])
        raise ReceivedFileError(f"the html could not be built: {said[:2000]}; nothing was written")
    return page
