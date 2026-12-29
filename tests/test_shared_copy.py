import hashlib
import json
import subprocess
from pathlib import Path

import pytest

import html_mcp_web

PACKAGE = Path(html_mcp_web.__file__).resolve().parent


@pytest.mark.parametrize("folder", ["static/shared", "static/katex", "static/katex/fonts", "shared"])
def test_the_shared_files_are_the_copies_their_manifest_names(folder: str) -> None:
    """The files in static/shared, which the page loads, with static/katex and its fonts, the
    KaTeX it draws math with, and in shared, the server modules, are
    written in tex-mcp-web and copied here by its scripts/share_page.py, never edited here: each
    is the copy its folder's manifest names, and no other file is in the folder. A change
    belongs in tex-mcp-web, copied again."""
    shared = PACKAGE / folder
    manifest = json.loads((shared / "MANIFEST.json").read_text(encoding="utf-8"))
    assert sorted(path.name for path in shared.iterdir() if path.is_file()) == sorted([*manifest["files"], "MANIFEST.json"])
    for name, digest in manifest["files"].items():
        assert hashlib.sha256((shared / name).read_bytes()).hexdigest() == digest, (
            f"{folder}/{name} differs from the copy of {manifest['source']}")


def test_the_shared_hook_files_are_the_copies_their_manifest_names() -> None:
    """plugin/hooks holds this tool's own hook beside the files the review tools' plugins
    share, the guide gates' record and the script that starts a hook with a Python that runs,
    written in tex-mcp-web and copied here by its scripts/share_page.py with a manifest of
    those files."""
    hooks = PACKAGE.parent / "plugin" / "hooks"
    manifest = json.loads((hooks / "MANIFEST.json").read_text(encoding="utf-8"))
    assert sorted(manifest["files"]) == ["guide_record.py", "python.sh"]
    for name, digest in manifest["files"].items():
        assert hashlib.sha256((hooks / name).read_bytes()).hexdigest() == digest, (
            f"plugin/hooks/{name} differs from the copy of {manifest['source']}")


def test_the_browser_the_tests_drive_is_the_copy_its_manifest_names() -> None:
    """tests/chrome.py, the browser the tests drive, is written in tex-mcp-web and copied here
    beside this tool's own tests by its scripts/share_page.py, never edited here: it is the copy
    the manifest in tests names. A change belongs in tex-mcp-web, copied again, and what only
    this tool's tests use is in tests/html_chrome.py."""
    tests = Path(__file__).resolve().parent
    manifest = json.loads((tests / "MANIFEST.json").read_text(encoding="utf-8"))
    assert "chrome.py" in manifest["files"]
    for name, digest in manifest["files"].items():
        assert hashlib.sha256((tests / name).read_bytes()).hexdigest() == digest, (
            f"tests/{name} differs from the copy of {manifest['source']}")


def test_git_keeps_the_line_ends_of_every_shared_file() -> None:
    """A copy is checked byte for byte, and git on Windows turns the line ends of a text file into
    the system's when it checks the file out. .gitattributes keeps every file a manifest names from
    that, so a file shared later needs its line there too."""
    root = PACKAGE.parent
    listed = subprocess.run(["git", "ls-files", "*MANIFEST.json"], cwd=root, capture_output=True, text=True, check=True)
    shared = [(root / manifest).parent.relative_to(root) / name
              for manifest in listed.stdout.split()
              for name in json.loads((root / manifest).read_text(encoding="utf-8")).get("files", {})]
    assert Path("tests/chrome.py") in shared
    asked = subprocess.run(["git", "check-attr", "-z", "--stdin", "text", "eol"], cwd=root, check=True,
                           input="".join(f"{path.as_posix()}\0" for path in shared), capture_output=True, text=True)
    fields = asked.stdout.split("\0")
    kept = {path for path, name, value in zip(fields[::3], fields[1::3], fields[2::3])
            if (name, value) in {("text", "unset"), ("eol", "lf")}}
    assert [path.as_posix() for path in shared if path.as_posix() not in kept] == []
