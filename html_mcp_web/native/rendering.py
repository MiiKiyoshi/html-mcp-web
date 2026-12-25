"""The blocks of an agent's insert_blocks, insert_picture and replace_picture, as the document kit
draws them: one page is built of the batch's html with the artifact's template, on the page the file
has at that place, read by Chrome and written by the kit's own exporter, as Export Word and Export
Hangul do. The file it gives is the fragment received/insert.py takes the blocks from."""
from __future__ import annotations

import html
import os
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Any

from html_mcp_web.received.package import ReceivedFileError
from html_mcp_web.template_content import ContentParser

DRAWN = ("insert_blocks", "insert_picture", "replace_picture")
_PICTURES = (".svg", ".png", ".jpg", ".jpeg", ".gif")
BUILD_SECONDS = 120.0


def draws(ops: list[dict]) -> bool:
    return any(isinstance(op, dict) and op.get("op") in DRAWN for op in ops)


def render(ops: list[dict], data: bytes, fmt: str, *, template: Path, content: Path, project_dir: Path) -> bytes | None:
    """The fragment of the operations *ops* for the file *data*, or None when one is not written as the
    host takes it, which then refuses it. *template*: the document template's folder; *content*: the
    page the file has or was made from, whose language and tables hold."""
    from html_mcp_web.document.model import PageBreak, Paragraph, read_document
    from html_mcp_web.received.insert import MARK, frame

    groups, places = {}, set()
    for number, op in enumerate(ops):
        if not isinstance(op, dict):
            return None
        if op.get("op") in DRAWN:
            groups[number] = _html(number, op, project_dir)
            if op["op"] != "replace_picture":  # which keeps its size, whatever the page
                places.add(op.get("after"))
    if None in groups.values() or not all(isinstance(place, str) and re.fullmatch(r"start|[bt]\d+", place) for place in places):
        return None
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
            model = read_document(page.as_uri(), project_dir)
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


def _html(number: int, op: dict[str, Any], project_dir: Path) -> str | None:
    """What the operation draws, as content of the document kit."""
    if op["op"] == "insert_blocks":
        inner = op.get("html")
        if not isinstance(inner, str):
            return None
        if re.search(r"<(header|footer|body|html|title)\b", inner, re.I):
            raise ReceivedFileError(f"op {number + 1} (insert_blocks): the html holds blocks alone, no page, header or footer; "
                                    "nothing was written")
        parser = ContentParser()
        try:
            parser.feed(inner)
            parser.close()
        except ValueError as error:
            raise ReceivedFileError(f"op {number + 1} (insert_blocks): {error}; nothing was written") from None
        return inner
    path, width, caption = op.get("path"), op.get("width"), op.get("caption")
    if not isinstance(path, str) or not isinstance(caption, str | None):
        return None
    if op["op"] == "insert_picture":
        if isinstance(width, bool) or not isinstance(width, int | float):
            return None
        width = f"{width:g}mm"
    else:
        width, caption = "100%", None
    where = f"op {number + 1} ({op['op']})"
    if Path(path).suffix.lower() not in _PICTURES or re.search(r"[#?%]|^[a-z]+:", path, re.I):
        raise ReceivedFileError(f"{where}: path must name an svg, png, jpg or gif file of the project; nothing was written")
    file = (project_dir / path).resolve()
    if not file.is_relative_to(project_dir.resolve()) or not file.is_file():
        raise ReceivedFileError(f"{where}: {path!r} is not a file inside the project; nothing was written")
    under = f"<figcaption>{html.escape(caption)}</figcaption>" if caption else ""
    return f'<figure><img src="{html.escape(path)}" alt="" style="width: {width}">{under}</figure>'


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
                                timeout=BUILD_SECONDS, env={**os.environ, "HTML_MCP_PROJECT": str(project_dir)})
    except subprocess.TimeoutExpired:
        raise ReceivedFileError(f"building the html took longer than {BUILD_SECONDS:g} s; nothing was written") from None
    if result.returncode:
        said = re.sub(r"^[\w.]+: ", "", (result.stderr or result.stdout).strip().rpartition("\n")[2])
        raise ReceivedFileError(f"the html could not be built: {said[:2000]}; nothing was written")
    page.write_text(page.read_text(encoding="utf-8").replace(
        "<head>", f'<head><base href="{html.escape(project_dir.resolve().as_uri())}/">', 1), "utf-8", newline="")
    return page
