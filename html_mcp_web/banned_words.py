"""The words a guideline bans: a banned-words.yaml beside its GUIDELINE.md.

The page's layout check looks for them in what a reader sees (static/layout-check.js). A
guideline without the file bans nothing, and the built-in guidelines have none."""

from __future__ import annotations

import functools
from pathlib import Path
from typing import Any

import yaml

FILE = "banned-words.yaml"


def read_lists(folders: list[Path]) -> list[dict[str, Any]]:
    """The list in each guideline folder that has one, as the layout check takes it: the
    guideline's name, whether the list covers the scripts, and its words, each a regular
    expression and the words to write instead. A list that cannot be used is given as its
    problem, which the check reports as an error."""
    lists = []
    for folder in folders:
        path = folder / FILE
        if path.is_file():
            made = path.stat()
            try:
                lists.append({"guideline": folder.name, **_parse(path, (made.st_mtime_ns, made.st_size))})
            except (ValueError, yaml.YAMLError) as error:
                lists.append({"guideline": folder.name, "problem": " ".join(f"{path}: {error}".split())})
    return lists


# Every state of a page carries the lists, and a list of 50 words takes 5 ms to read.
@functools.lru_cache(maxsize=32)
def _parse(path: Path, stamp: tuple[int, int]) -> dict[str, Any]:
    data = yaml.safe_load(path.read_text(encoding="utf-8"))
    if not isinstance(data, dict) or not set(data) <= {"words", "scripts"} or not isinstance(data.get("words"), list):
        raise ValueError("the file holds words, a list, and may hold scripts")
    scripts = data.get("scripts", False)
    if not isinstance(scripts, bool):
        raise ValueError("scripts must be true or false")
    words = []
    for number, entry in enumerate(data["words"], start=1):
        if not isinstance(entry, dict) or not set(entry) <= {"pattern", "use"} \
                or not all(isinstance(value, str) and value for value in entry.values()) or "pattern" not in entry:
            raise ValueError(f"entry {number} of words needs a pattern and may have a use, both text. "
                             "Put text that YAML reads otherwise, such as a number, in single quotes")
        words.append(dict(entry))
    return {"scripts": scripts, "words": words}
