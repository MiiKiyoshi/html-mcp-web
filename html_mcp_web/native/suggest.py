"""A change to a deck suggested on a comment thread: a batch of edit_document's operations, kept as given
with the revision it was written on, until the reviewer applies or rejects it. PowerPoint has no tracked
changes to hold one in the file.
"""
from __future__ import annotations

import html
import json
import re
from typing import TYPE_CHECKING, Any

from html_mcp_web.comments import SuggestedEdit
from html_mcp_web.native.review import _plain, allowed

if TYPE_CHECKING:
    from html_mcp_web.native.session import Coordinator

#: A block as read_document writes it: its ref, and its text after what kind of box it is in.
_LINE = re.compile(r"(\S+) ¶ ?(.*)")
_SLIDE = re.compile(r"s(\d+)")
#: How many letters of a new slide's words the thread shows.
_WORDS = 200


async def suggested(coordinator: Coordinator, file: str, revision: int, sha256: str | None, ops: list[dict]) -> SuggestedEdit:
    """The batch *ops* for the file *file* as a suggestion, tried on *revision*, the file as it is now, and
    written nowhere."""
    allowed(ops)
    if not await coordinator.tried(revision, ops, sha256):
        raise ValueError("the operations leave the file as it is")
    slides = [int(slide[1]) for op in ops if (slide := _SLIDE.match(str(_block(op))))]
    read = await coordinator.read(None, f"{min(slides)}-{max(slides)}" if slides else "1-1")
    texts = {match[1]: _plain(match[2])[0] for line in read["text"].splitlines() if (match := _LINE.fullmatch(line))}
    return SuggestedEdit(file=file, changes=[_shown(op, texts) for op in ops],
                         batch={"revision": revision, "sha256": sha256 or read["sha256"], "ops": ops})


def _block(op: dict[str, Any]) -> Any:
    """The block whose text *op* may write."""
    return f"{op.get('slide')}.n" if op.get("op") == "set_notes" else op.get("block") or op.get("cell")


def _shown(op: dict[str, Any], texts: dict[str, str]) -> tuple[str, str]:
    """What the thread shows of *op*: the text it replaces and the one it puts there; or, of one that
    replaces none, nothing and a line that says it."""
    if "find" in op and "with" in op:
        return str(op["find"]), str(op["with"])
    old = re.sub(r"[\r\v]", "\n", texts.get(str(_block(op)), "")).replace("\ufffc", "…")
    if old and isinstance(op.get("text"), str):
        return old, op["text"]
    fields = [_field(name, value) for name, value in op.items() if name != "op"]
    return "", f"{str(op.get('op')).replace('_', ' ').capitalize()}: {', '.join(fields)}"


def _field(name: str, value: Any) -> str:
    if name == "html" and isinstance(value, str):
        # Its words, a slide's title first, on the one line the thread has for it.
        words = re.sub(r"<[^>]*>", " ", re.sub(r"<[^>]*\bdata-title=([\"'])(.*?)\1[^>]*>", r" \2: ", value))
        words = " ".join(html.unescape(words).split())
        return f"“{words if len(words) <= _WORDS else words[:_WORDS].rstrip() + '…'}”"
    if isinstance(value, dict):
        value = " ".join(f"{side} {length}" for side, length in value.items())
    if isinstance(value, str) and (slide := _SLIDE.fullmatch(value)):
        value = f"slide {slide[1]}"
        return value if name == "slide" else f"{name} {value}"
    if isinstance(value, list) and all(isinstance(one, str) for one in value):
        value = " | ".join(value)
    return f"{name} {value if isinstance(value, str) else json.dumps(value, ensure_ascii=False)}"
