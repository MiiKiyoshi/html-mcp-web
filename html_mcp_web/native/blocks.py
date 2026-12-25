"""The operations of a Word or Hangul batch that the editors' host does not have (own.py): blocks written as
the document kit's html, and pictures. rendering.py draws what is new, here its places are found, and
received/insert.py puts it into the file."""
from __future__ import annotations

import asyncio
import functools
import re
from pathlib import Path
from typing import Any

from html_mcp_web.native import own
from html_mcp_web.native.own import refused
from html_mcp_web.received.package import Package

_BLOCK = re.compile(r"[bt]\d{1,6}")
_LINE = re.compile(r"([bthf]\d{1,6})(?:\.r(\d{1,6})\.c(\d{1,6}))?(?:\.p(\d{1,6}))?")
#: What the host's lines put round words of a Word file that are in a tracked change (editors/host/markup.mjs).
_TRACKED = r"(?<!\\)\{(?:deleted|inserted|moved away|moved here): "


def _line(value: Any) -> bool:
    return isinstance(value, str) and _LINE.fullmatch(value) is not None


_AFTER = ("after", lambda value: value == "start" or _line(value), True)
OPERATIONS: dict[str, own.Fields] = {
    "insert_blocks": [_AFTER, own.HTML],
    "insert_picture": [_AFTER, ("width", lambda value: own.size(value, 0, 1000), True), ("caption", own.named, False), *own.PICTURE],
    "replace_picture": [("block", _line, True), *own.PICTURE],
}


def check(ops: list[dict[str, Any]], labels: list[str]) -> None:
    """Refuse a place that is no block of the body."""
    for op, at in zip(ops, labels):
        if op["op"] in OPERATIONS and "after" in op and op["after"] != "start" and not _BLOCK.fullmatch(op["after"]):
            raise refused(f"{at}: it goes after a block of the body, as b12 or t13, or at the start")
        if op["op"] == "replace_picture" and op["block"][0] in "hf":
            raise refused(f"{at}: a picture in a header or footer cannot be replaced here")


async def composed(coordinator: Any, work: Path, then: bytes, data: bytes, ops: list[dict[str, Any]], labels: list[str],
                   blocks: list[str]) -> tuple[bytes, list[str], list[str]]:
    """The file *data*, which the host's part of the batch made of *then* and whose *blocks* it changed, with the
    batch's new blocks and pictures; the refs of all it changed; notes."""
    loop = asyncio.get_running_loop()
    if coordinator.fmt == "docx" and await loop.run_in_executor(None, _tracks, then):
        raise refused("the file tracks its changes, and new blocks and pictures cannot be proposed as tracked changes; "
                      "propose words, or ask the owner to turn tracking off")
    named = [int(_LINE.fullmatch(ref)[1][1:]) for op in ops if op["op"] in OPERATIONS
             for ref in (op.get("after"), op.get("block")) if ref and ref != "start"]
    file = work / f"read.{coordinator.fmt}"
    file.write_bytes(await coordinator.shown(then))
    read = await coordinator.host.read(file, coordinator.fmt, None, f"{min(named, default=0)}-{max(named, default=0)}",
                                       limit=2**40)
    lines = dict(re.findall(r"^(\S+) (.*)$", read["text"], flags=re.M))
    plan = placed(ops, labels, lines, read["refs"], coordinator.fmt)
    changed = [f"{op['block'][0]}{place['at']}" for place in plan["places"] if "block" in (op := ops[place["op"]])]
    made = work / f"made.{coordinator.fmt}"
    made.write_bytes(await coordinator.kit.draw(ops, then))
    out, result = await own.compose(coordinator, work, data, {**plan, "ops": ops, "made": coordinator.kit.made,
                                                             "blocks": list(dict.fromkeys([*blocks, *changed]))}, made)
    return out, result["refs"], result["notes"]


def _tracks(data: bytes) -> bool:
    package = Package.open(data)
    found = package.xml("word/settings.xml").find("{*}trackRevisions") if "word/settings.xml" in package.names else None
    return found is not None and next(iter(found.attrib.values()), "1").lower() not in ("0", "false", "off")


def placed(ops: list[dict[str, Any]], labels: list[str], lines: dict[str, str], count: int, fmt: str) -> dict[str, Any]:
    """Where the worker puts what is new, in the file as the host's part of the batch leaves it: {"held": how many
    blocks that has, "places": for each operation, by its number from 0, how many of them stand before its new
    blocks, in the file's order; or the block *at* that holds its picture, a table's in the cell's paragraph
    {row, col, para}}. *lines*: the host's, by their refs, of the blocks named, of the *count* it reads."""
    live: list[Any] = list(range(count))
    behind: dict[str, Any] = {}  # what the batch put last after each block
    gone: dict[str, int] = {}

    def there(ref: str, at: str) -> int:
        top = _LINE.fullmatch(ref)[1]
        if ref not in lines:
            raise refused(f"{at}: there is no {'block' if ref == top else 'paragraph'} {ref}")
        if top in gone:
            raise refused(f"{at}: op {gone[top] + 1} deletes it")
        return int(top[1:])

    for number, (op, at) in enumerate(zip(ops, labels)):
        if op["op"] == "delete_block":
            live.remove(int(op["block"][1:]))
            gone[op["block"]] = number
        elif op["op"] in ("insert_paragraph", "insert_blocks", "insert_picture"):
            after = op["after"]
            if op["op"] in OPERATIONS and after != "start":
                there(after, at)
                if fmt == "docx" and re.search(_TRACKED + r"¶\}$", lines[after]):
                    raise refused(f"{at}: the end of {after} is a tracked change; wait until the owner has decided")
            last = behind.get(after, None if after == "start" else int(after[1:]))
            behind[after] = (op["op"] in OPERATIONS, number)
            live.insert(0 if last is None else live.index(last) + 1, behind[after])
    held = [one for one in live if isinstance(one, int) or not one[0]]
    places: list[dict[str, int]] = []
    before = 0
    for one in live:
        if isinstance(one, int) or not one[0]:
            before += 1
        else:
            places.append({"op": one[1], "at": before})
    for number, (op, at) in enumerate(zip(ops, labels)):
        if op["op"] != "replace_picture":
            continue
        ref = op["block"]
        place = {"op": number, "at": held.index(there(ref, at))}
        if fmt == "docx" and re.search(_TRACKED, lines[ref]):
            raise refused(f"{at}: {ref} holds a tracked change; wait until the owner has decided")
        top, row, col, para = _LINE.fullmatch(ref).groups()
        if row is not None:
            now = int(row)
            for other, one in enumerate(ops):
                if one["op"] == "delete_row" and one["table"] == top:
                    if one["row"] == int(row):
                        raise refused(f"{at}: op {other + 1} deletes its row")
                    now -= one["row"] < int(row)
                now += one["op"] == "insert_row" and one["table"] == top and one["after"] < int(row)
            place |= {"row": now, "col": int(col), "para": int(para)}
        elif top[0] == "t":
            raise refused(f"{at}: {ref} is a table; name the paragraph of its cell, as {ref}.r0.c0.p0")
        places.append(place)
    return {"held": len(held), "places": places}


class Kit:
    """What draws the new blocks and pictures for the coordinator of *alias*, whose file is in *folder*: the document
    template of its artifact, else the neutral one, and Chrome. *made*: the kit's exporter wrote the file."""

    def __init__(self, server: Any, alias: str, folder: Path, fmt: str, made: bool):
        self.server, self.alias, self.folder, self.fmt, self.made = server, alias, folder, fmt, made

    async def draw(self, ops: list[dict[str, Any]], data: bytes) -> bytes:
        """rendering.py's fragment of *ops* for the file *data*."""
        from html_mcp_web.config import NEUTRAL, _template_dir, get_template_dir, resolve_on_disk, template_layout
        from html_mcp_web.native.rendering import render

        config = self.server.config
        template, page = get_template_dir(config, self.alias), self.folder / "content.html"
        if template is None or template_layout(template) != "document":
            template = _template_dir(NEUTRAL["document"])
        if self.made and (content := config.artifacts[self.alias].content) is not None:
            page = resolve_on_disk(self.server.project_dir, content)
        async with self.server.pdf_lock:
            return await asyncio.get_running_loop().run_in_executor(None, functools.partial(
                render, ops, data, self.fmt, template=template, content=page, project_dir=self.server.project_dir,
                served=functools.partial(own.served, self.server, self.alias, layout="document")))
