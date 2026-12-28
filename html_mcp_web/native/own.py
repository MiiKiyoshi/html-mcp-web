"""The operations of a batch that html-mcp does itself, which the editors' host does not have: slides, blocks,
pictures and frames (slides.py for a PowerPoint file, blocks.py for a Word or Hangul one).

The host does its own operations of the batch first. The others are then planned on the file it made, every
ref still naming the file as it was read, and written by the worker ("compose"), so the batch stays one
revision and all or nothing. A format's module has OPERATIONS, their fields; check(), what else the batch
must be; and composed(), which does them.
"""
from __future__ import annotations

import contextlib
import json
import math
import re
import uuid
from collections.abc import Callable, Iterator
from pathlib import Path
from types import ModuleType
from typing import Any

from html_mcp_web.received.package import ReceivedFileError


def text(value: Any) -> bool:
    return isinstance(value, str) and not re.search(r"[\r\n]", value)


def named(value: Any) -> bool:
    return text(value) and bool(value.strip())


def size(value: Any, least: float, most: float) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value) and least < value <= most


#: An operation's fields as editors/host/ops.mjs has the host's: the name, the test, whether it must be there.
Fields = list[tuple[str, Callable[[Any], bool], bool]]
HTML = ("html", lambda value: isinstance(value, str) and bool(value.strip()), True)
PICTURE: Fields = [("path", named, True), ("source", named, False), ("alt", text, False)]


def refused(message: str) -> ReceivedFileError:
    return ReceivedFileError(f"{message}; nothing was written")


def _does(fmt: str) -> ModuleType:
    from html_mcp_web.native import blocks, slides

    return slides if fmt == "pptx" else blocks


def among(ops: list[dict[str, Any]], fmt: str) -> bool:
    """Whether the batch *ops* holds an operation the host does not have."""
    return any(name in _does(fmt).OPERATIONS for op in ops if isinstance(name := op.get("op"), str))


def unknown_to_host(ops: list[dict[str, Any]], fmt: str, then: bytes) -> dict[int, Fields]:
    """Which of *ops* on the file *then* the host does not do, by their place in the batch, with their fields."""
    does = _does(fmt)
    found = {at: does.OPERATIONS[name] for at, op in enumerate(ops) if isinstance(name := op.get("op"), str) and name in does.OPERATIONS}
    return found | (does.equations(ops, then) if fmt == "pptx" else {})


def _check(op: dict[str, Any], at: str, fields: Fields) -> None:
    for key in op.keys() - {"op", *(name for name, _, _ in fields)}:
        raise refused(f"{at}: it takes no '{str(key)[:60]}'")
    for name, test, needed in fields:
        if op.get(name) is None:
            if needed:
                raise refused(f"{at}: it needs '{name}'")
        elif not test(op[name]):
            raise refused(f"{at}: '{name}' cannot be {json.dumps(op[name], ensure_ascii=False)[:60]}")


async def edited(coordinator: Any, work: Path, then: bytes, ops: list[dict[str, Any]], author: str,
                 number: int, mine: dict[int, Fields]) -> tuple[bytes, list[str], list[str]]:
    """Coordinator.edited() for a batch that holds one of these operations; *mine* is unknown_to_host()'s."""
    from html_mcp_web.native.markup import still

    does = _does(coordinator.fmt)
    if at := next((at for at, op in enumerate(ops, 1) if not isinstance(op.get("op"), str)), None):
        raise refused(f"op {at}: it names no operation")
    labels = [f"op {at} ({op['op']} {op.get('block') or op.get('slide') or op.get('after') or ''}".rstrip() + ")"
              for at, op in enumerate(ops, 1)]
    for at, fields in mine.items():
        _check(ops[at], labels[at], fields)
    ops = [{**op, "equation": True} if at in mine and op["op"] not in does.OPERATIONS else op for at, op in enumerate(ops)]
    does.check(ops, labels)
    ops = [{**op, "html": still(op["html"], at, coordinator.project_dir)}
           if op["op"] in does.OPERATIONS and "html" in op else op for op, at in zip(ops, labels)]
    hosts = [at for at in range(len(ops)) if at not in mine]
    data, blocks, notes = then, [], []
    if hosts:
        try:
            data, blocks, notes = await coordinator.edited(work, then, [ops[at] for at in hosts], author, number)
        except ReceivedFileError as error:
            # The host counts the operations it was given.
            raise ReceivedFileError(re.sub(r"(^|: )op (\d+)(?= )", lambda found: f"{found[1]}op {hosts[int(found[2]) - 1] + 1}",
                                           str(error))) from None
    out, refs, more = await does.composed(coordinator, work, then, data, ops, labels, blocks)
    return out, refs, [*notes, *more]


@contextlib.contextmanager
def served(server: Any, alias: str, page: Path, layout: str) -> Iterator[tuple[str, tuple[str, ...]]]:
    """The built *page* on the server for its own browser, whatever the review page of *alias* shows: its address,
    and those of the folders it reads pictures and styles from."""
    from html_mcp_web.server import artifact_address, artifact_html

    name, origin = uuid.uuid4().hex, f"http://127.0.0.1:{server.config.port}"
    server.pieces[name] = artifact_html(page, layout, server.static_dir)
    try:
        yield f"{origin}{artifact_address(alias)}/artifact?piece={name}", (f"{origin}/project/", f"{origin}/static/")
    finally:
        del server.pieces[name]


async def compose(coordinator: Any, work: Path, data: bytes, plan: dict[str, Any], made: Path | None) -> tuple[bytes, dict]:
    """The file *data* with the *plan* done on it by the worker, and what the worker says of it. *made*: the file
    the kit's exporter wrote of what is new."""
    file, job, out = (work / f"{name}" for name in (f"now.{coordinator.fmt}", "plan.json", f"composed.{coordinator.fmt}"))
    file.write_bytes(data)
    job.write_text(json.dumps(plan), "utf-8")
    answer = await coordinator.child({"do": "compose", "file": str(file), "plan": str(job),
                                      "made": None if made is None else str(made), "out": str(out)})
    if "refused" in answer:
        raise ReceivedFileError(str(answer["refused"]))
    if "result" not in answer:
        from html_mcp_web.native.session import Failed

        raise Failed(f"the batch could not be written: {answer.get('failed', 'no answer')}")
    return out.read_bytes(), answer["result"]


def with_sources(lines: str, data: bytes, fmt: str) -> str:
    """The host's *lines* of the file *data* with the source each picture keeps."""
    if fmt == "pptx":
        from html_mcp_web.received.pptx_compose import pictures
    else:
        from html_mcp_web.received.insert import pictures

    sources = dict(pictures(data))

    def line(found: re.Match) -> str:
        kept = sources.get(found[1])
        # A drawing the host shows in another way leaves the order of the pictures unknown.
        if kept is None or re.findall(r"\\.|\{picture\}", found[2]).count("{picture}") != len(kept):
            return found[0]
        each = iter(kept)
        return f"{found[1]} " + re.sub(r"\\.|\{picture\}", lambda one: one[0] if one[0] != "{picture}" else _said(next(each)),
                                       found[2])
    return re.sub(r"^(\S+) (.*)$", line, lines, flags=re.M) if sources else lines


def _said(source: str | None) -> str:
    if source is None:
        return "{picture}"
    said = "".join(f"\\{one}" if one in "\\*_{}[]¶" else one if one.isprintable() else " " for one in source)
    return f"{{picture source: {said}}}"
