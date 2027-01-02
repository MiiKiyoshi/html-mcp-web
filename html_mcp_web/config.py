"""Project configuration for html-mcp-web."""

import contextlib
import os
import re
import shutil
import sys
import tempfile
import unicodedata
from dataclasses import dataclass, field, replace
from pathlib import Path, PurePosixPath
from typing import Any, Literal
from urllib.parse import quote

import yaml

from .shared import accounts, agents, shared_file

DEFAULT_CONFIG_NAME = ".html-mcp-web.yaml"
DEFAULT_PORT = 8765
DEFAULT_WATCH = ["*.html", "*.css", "*.js", "*.svg", "*.png", "*.jpg", "*.jpeg", "*.gif", "*.webp"]
USER_CONFIG_DIR = Path.home() / ".config" / "html-mcp-web"
LayoutMode = Literal["slides", "report", "document"]
LAYOUT_MODES = {"slides", "report", "document"}
# What a person is told of each layout, by what they get. The layout `report` is a two-column
# paper: the key stays for the configs that name it, and a person reads "paper".
KIND_NAMES = {"document": "document", "slides": "slides", "report": "paper"}
KIND_DESCRIPTIONS = {
    "document": "Document (A4, one column, exports Word, Hangul and PDF)",
    "slides": "Slides (16:9, exports PowerPoint)",
    "report": "Paper (A4, two columns like a journal, exports PDF)",
}
# The layout key of each kind a person may name: "paper" is written `report` in the config.
LAYOUT_OF_KIND = {"document": "document", "slides": "slides", "paper": "report", "report": "report"}
# The Office files each layout can be edited in (ArtifactConfig.file). A paper's two columns have none.
FILE_FORMATS = {"slides": ("pptx",), "document": ("docx", "hwpx")}


def now_a_file(alias: str, received: str) -> str:
    """What an agent still working on the HTML of the artifact *alias* is told once its owner edits it in a
    file made from it; *received* names a file of its format, or is the format."""
    return (f"{alias} is a file now, document.{received.rpartition('.')[2]}, made from its page, whose HTML is shown "
            "nowhere any more: call guide() again")


class DuplicateNameError(ValueError):
    """Two names or paths differ only in Unicode normalisation and cannot be told apart."""


def nfc(text: str) -> str:
    """*text* in Unicode NFC, the form names are compared in so NFD names from macOS match NFC."""
    return unicodedata.normalize("NFC", text)


def resolve_on_disk(base: Path, path: str | Path) -> Path:
    """Locate *path* (relative to *base*, or absolute) on disk, matching each segment in Unicode
    NFC while returning the real on-disk spelling without renaming anything. Refuses a folder
    holding two entries that differ only in Unicode normalisation."""
    target = Path(path)
    base_resolved = base.resolve()
    if target.is_absolute():
        prefix = base_resolved.parts
        if len(target.parts) >= len(prefix) and all(nfc(a) == nfc(b) for a, b in zip(target.parts, prefix)):
            current = base_resolved
            parts = target.parts[len(prefix):]
            scoped = True
        else:
            current = Path(target.anchor)
            parts = target.parts[1:]
            scoped = False
    else:
        current = base
        parts = target.parts
        scoped = True

    for part in parts:
        if not part or part == ".":
            continue
        if part == "..":
            current = current.parent
            continue
        can_scan = current.is_dir() and (not scoped or current.resolve().is_relative_to(base_resolved))
        if can_scan:
            wanted = nfc(part)
            try:
                with os.scandir(current) as entries:
                    matches = [
                        entry.name
                        for entry in entries
                        if entry.name == wanted or (not entry.name.isascii() and nfc(entry.name) == wanted)
                    ]
            except OSError:
                matches = []
            if len(matches) > 1:
                listed = ", ".join(repr(name) for name in sorted(matches))
                raise DuplicateNameError(
                    f"duplicate names in {current} differing only in Unicode normalisation: {listed}"
                )
            if len(matches) == 1:
                current = current / matches[0]
                continue
        current = current / part
    return current


# An artifact goes by one name, its alias: the review page's tab shows it, the tools take it,
# and the server's addresses and the files kept for the artifact are named after it.
@dataclass(frozen=True)
class ArtifactConfig:
    layout: LayoutMode
    main: str
    template: str | None = None
    content: str | None = None
    received: str | None = None
    # The Office file a slides or document artifact is edited in since somebody pressed Edit on it.
    # main and content name the page it was made from, which is kept and no longer followed.
    file: str | None = None

    def served(self) -> "ArtifactConfig":
        """The artifact as the server shows it: with a file, the page made from that file, all in the
        file's folder, as a received file's is; otherwise itself."""
        if self.file is None:
            return self
        path = PurePosixPath(self.file)
        return replace(self, main=str(path.with_name("document.html")), content=str(path.with_name("content.html")),
                       received=str(path.with_name(f"received{path.suffix}")))

    @classmethod
    def from_dict(cls, alias: str, data: dict[str, Any]) -> "ArtifactConfig":
        unknown = set(data) - {"layout", "main", "template", "content", "received", "file"}
        if unknown:
            raise ValueError(f"artifact {alias!r} has unknown keys: {', '.join(sorted(unknown))}")
        if not alias.strip() or alias != alias.strip():
            raise ValueError(f"artifact alias {alias!r} must not be empty or start or end with a space")
        if "layout" not in data:
            raise ValueError(f"artifact {alias!r} requires layout")
        if "main" not in data:
            raise ValueError(f"artifact {alias!r} requires main")
        # A paper may be written by its kind, and is kept under its layout's key.
        layout = LAYOUT_OF_KIND.get(str(data["layout"]), str(data["layout"]))
        main = str(data["main"])
        template = str(data["template"]) if "template" in data and data["template"] else None
        content = str(data["content"]) if "content" in data and data["content"] else None
        received = str(data["received"]) if "received" in data and data["received"] else None
        if layout not in LAYOUT_MODES:
            raise ValueError(f"artifact {alias!r} layout must be document, slides or paper (written report)")
        if not main.endswith((".html", ".htm")):
            raise ValueError(f"artifact {alias!r} main must name an HTML file")
        if (template is None) != (content is None):
            raise ValueError(f"artifact {alias!r} template and content must be set together")
        if template is not None and not re.fullmatch(r"[A-Za-z0-9_-]+", template):
            raise ValueError(f"artifact {alias!r} template must be a directory name under templates/")
        if content is not None:
            if not content.endswith((".html", ".htm")):
                raise ValueError(f"artifact {alias!r} content must name an HTML file")
            if PurePosixPath(nfc(content)) == PurePosixPath(nfc(main)):
                raise ValueError(f"artifact {alias!r} content and main must differ")
        if received is not None:
            if layout != "document" or template is None:
                raise ValueError(f"artifact {alias!r} received applies to document artifacts with a template")
            if received.endswith((".ppt", ".pptm")):
                raise ValueError(f"artifact {alias!r} received names a .ppt or .pptm file; save it in PowerPoint as .pptx")
            if not received.endswith((".docx", ".hwpx", ".pptx")):
                raise ValueError(f"artifact {alias!r} received must name a .docx, .hwpx or .pptx file")
            if PurePosixPath(nfc(received)).parent != PurePosixPath(nfc(content)).parent:
                raise ValueError(f"artifact {alias!r} received must sit in the content's folder")
        file = str(data["file"]) if "file" in data and data["file"] else None
        if file is not None:
            if received is not None:
                raise ValueError(f"artifact {alias!r} has received and file; a received file is edited in its own folder")
            formats = FILE_FORMATS.get(layout, ())
            if PurePosixPath(file).name not in {f"document.{fmt}" for fmt in formats}:
                raise ValueError(f"artifact {alias!r} file must name document.pptx for slides, or document.docx or "
                                 "document.hwpx for a document")
            if PurePosixPath(nfc(file)).parent in {PurePosixPath(nfc(name)).parent for name in (main, content) if name}:
                raise ValueError(f"artifact {alias!r} file must sit in a folder of its own")
        return cls(layout=layout, main=main, template=template, content=content, received=received, file=file)

    def to_dict(self) -> dict[str, Any]:
        data: dict[str, Any] = {"layout": self.layout, "main": self.main}
        if self.template is not None:
            data["template"] = self.template
            data["content"] = self.content
            if self.received is not None:
                data["received"] = self.received
        if self.file is not None:
            data["file"] = self.file
        return data


@dataclass
class Config:
    artifacts: dict[str, ArtifactConfig]
    guideline: str | None = None
    watch: list[str] = field(default_factory=lambda: list(DEFAULT_WATCH))
    ignore: list[str] = field(default_factory=list)
    port: int = DEFAULT_PORT
    # The agents the bell can call beside the session listening, by name (shared/agents.py).
    agents: dict[str, dict[str, list[str]]] = field(default_factory=dict)
    # Whether the page asks once a day whether this install is behind (shared/update.py).
    update_check: bool = True
    # Whether layout() reports the words a guideline bans (banned_words.py).
    banned_words: bool = True
    # Whether the page answers only a browser that opened its link with the reviewer's token,
    # for a machine other people log in to (page_token.py).
    page_token: bool = False
    # The accounts of this machine the page is shared with (shared/accounts.py): once set, even
    # empty, the page answers only its owner and them, and the page token is not used.
    share: list[str] | None = None
    # The origins of pages other than loopback ones (localhost, *.localhost, 127.0.0.1, [::1]) that
    # may frame the review page and be told which artifact it shows, as a tunnel's https address
    # for labdeck seen from another machine. None by default.
    frame_hosts: list[str] = field(default_factory=list)
    # The Node the editors' hosts run with, when not the one on PATH (native/editors.py).
    node: str | None = None
    config_path: Path | None = None

    @classmethod
    def from_dict(cls, data: dict[str, Any], config_path: Path | None = None) -> "Config":
        unknown = set(data) - {"artifacts", "guideline", "watch", "ignore", "port", "agents", "update_check",
                                "banned_words", "page_token", "share", "frame_hosts", "node"}
        if unknown:
            raise ValueError(f"unknown configuration keys: {', '.join(sorted(unknown))}")
        if "artifacts" not in data or not isinstance(data["artifacts"], dict) or not data["artifacts"]:
            raise ValueError("artifacts must be a non-empty mapping")
        artifacts = {
            str(alias): ArtifactConfig.from_dict(str(alias), value)
            for alias, value in data["artifacts"].items()
            if isinstance(value, dict)
        }
        if len(artifacts) != len(data["artifacts"]):
            raise ValueError("each artifact must be a mapping")
        seen_aliases: dict[str, str] = {}
        for alias in artifacts:
            key = nfc(alias)
            other = seen_aliases.setdefault(key, alias)
            if other != alias:
                raise DuplicateNameError(
                    f"duplicate artifact aliases differing only in Unicode normalisation: {other!r} and {alias!r}"
                )
        main_files = [PurePosixPath(nfc(artifact.main)).as_posix() for artifact in artifacts.values()]
        if len(set(main_files)) != len(main_files):
            raise ValueError("artifact main files must be unique")
        # Each artifact keeps its content and main files in a folder of its own: decks whose
        # files shared one folder were taken for one another, an edit made in the wrong deck's
        # file. Two artifacts with a file in one folder stop the configuration.
        folders: dict[str, str] = {}
        for alias, artifact in artifacts.items():
            for name in (artifact.main, artifact.content, artifact.received, artifact.file):
                if name is None:
                    continue
                folder = PurePosixPath(nfc(name)).parent.as_posix()
                other = folders.setdefault(folder, alias)
                if other != alias:
                    raise ValueError(
                        f"artifacts {other!r} and {alias!r} keep their files in one folder, "
                        f"{folder!r}. Give each artifact a folder of its own for its content and main files")
        # The review server serves and watches only the config's folder.
        if config_path is not None:
            root = config_path.parent.resolve()
            for alias, artifact in artifacts.items():
                for name in (artifact.main, artifact.content, artifact.received, artifact.file):
                    if name is not None and not resolve_on_disk(root, name).resolve().is_relative_to(root):
                        raise ValueError(
                            f"artifact {alias!r} names {name!r} outside {root}. An artifact's files sit in "
                            f"the config's folder or a subfolder, and a config is found from every folder below "
                            f"it, so a config in a folder that holds the document serves it")
        guideline = data.get("guideline")
        if guideline is not None and (
            not isinstance(guideline, str) or not re.fullmatch(r"[A-Za-z0-9_-]+", guideline)
        ):
            raise ValueError("guideline must be a directory name under guidelines/")
        watch = [str(value) for value in data["watch"]] if "watch" in data else list(DEFAULT_WATCH)
        ignore = [str(value) for value in data["ignore"]] if "ignore" in data else []
        port = int(data["port"]) if "port" in data else DEFAULT_PORT
        if not 1 <= port <= 65535:
            raise ValueError("port must be between 1 and 65535")
        update_check = data.get("update_check", True)
        if not isinstance(update_check, bool):
            raise ValueError("update_check must be true or false")
        banned_words = data.get("banned_words", True)
        if not isinstance(banned_words, bool):
            raise ValueError("banned_words must be true or false")
        page_token = data.get("page_token", False)
        if not isinstance(page_token, bool):
            raise ValueError("page_token must be true or false")
        node = data.get("node")
        if node is not None and (not isinstance(node, str) or not node
                                 or ("/" in node or "\\" in node) and not Path(node).expanduser().is_absolute()):
            raise ValueError("node must be the absolute path of a Node program, or a name found on PATH")
        return cls(artifacts=artifacts, guideline=guideline, watch=watch, ignore=ignore,
                   port=port, agents=agents.parse(data.get("agents")), update_check=update_check,
                   banned_words=banned_words, page_token=page_token, share=_share(data), frame_hosts=_frame_hosts(data),
                   node=node, config_path=config_path)

    def shared_uids(self) -> frozenset[int] | None:
        """The uids of the accounts in share, or None while the page is not shared."""
        return None if self.share is None else frozenset(accounts.uid_of(name) for name in self.share)

    def to_dict(self) -> dict[str, Any]:
        data = {
            "artifacts": {alias: artifact.to_dict() for alias, artifact in self.artifacts.items()},
            "watch": list(self.watch),
            "ignore": list(self.ignore),
            "port": self.port,
        }
        if self.guideline is not None:
            data["guideline"] = self.guideline
        if self.agents:
            data["agents"] = self.agents
        if not self.update_check:
            data["update_check"] = False
        if not self.banned_words:
            data["banned_words"] = False
        if self.page_token:
            data["page_token"] = True
        if self.share is not None:
            data["share"] = list(self.share)
        if self.frame_hosts:
            data["frame_hosts"] = list(self.frame_hosts)
        if self.node is not None:
            data["node"] = self.node
        return data


def _frame_hosts(data: dict[str, Any]) -> list[str]:
    """The origins frame_hosts names, each a scheme, a host and an optional port, as
    https://tool.example.org or http://box.lan:8765."""
    raw = data.get("frame_hosts") or []
    if not isinstance(raw, list) or not all(isinstance(origin, str) for origin in raw):
        raise ValueError("frame_hosts must be a list of origins, as https://tool.example.org")
    for origin in raw:
        if not re.fullmatch(r"https?://(\[[0-9A-Fa-f:.]+\]|[A-Za-z0-9.-]+)(:\d{1,5})?", origin):
            raise ValueError(f"frame_hosts: {origin!r} is not an origin: a scheme, a host and an optional port, "
                             "as https://tool.example.org, with no path")
        # A browser writes an origin without its scheme's own port and without a trailing dot,
        # so an entry written with either would never match.
        if origin.lower().startswith("https://") and origin.endswith(":443") or \
                origin.lower().startswith("http://") and origin.endswith(":80"):
            raise ValueError(f"frame_hosts: write {origin!r} without its scheme's own port, as "
                             f"{origin.rsplit(':', 1)[0]!r}: a browser leaves it out of an origin")
        if re.search(r"\.(:\d+)?$", origin):
            raise ValueError(f"frame_hosts: write {origin!r} without the dot after its host: "
                             "a browser leaves it out of an origin")
    return [origin.lower() for origin in raw]


def _share(data: dict[str, Any]) -> list[str] | None:
    """The accounts share names, each one this machine has, or None when it is unset."""
    raw = data.get("share")
    if raw is None:
        return None
    if not isinstance(raw, list) or not all(isinstance(name, str) for name in raw):
        raise ValueError("share must be a list of account names on this machine")
    if not sys.platform.startswith("linux"):
        raise ValueError("share: sharing needs Linux, where the page can tell the accounts apart")
    for name in raw:
        accounts.uid_of(name)
    return list(raw)


def find_config(start_dir: Path | None = None) -> Path | None:
    current = (start_dir if start_dir is not None else Path.cwd()).resolve()
    while True:
        candidate = current / DEFAULT_CONFIG_NAME
        if candidate.exists():
            return candidate
        if current == current.parent:
            return None
        current = current.parent


def load_config(path: Path | None = None) -> Config:
    config_path = path if path is not None else find_config()
    if config_path is None:
        raise FileNotFoundError(
            f"{DEFAULT_CONFIG_NAME} was not found. In the project directory, run: "
            "html-mcp-web init --name talk --layout slides --main artifacts/talk/slides.html --port 8765 "
            "(with the name, layout, file and port the user chose)"
        )
    loaded = yaml.safe_load(config_path.read_text(encoding="utf-8"))
    if not isinstance(loaded, dict):
        raise ValueError(f"{config_path} must contain a YAML mapping")
    config = Config.from_dict(loaded, config_path=config_path.resolve())
    for guideline in get_guideline_files(config):
        if not guideline.is_file():
            raise FileNotFoundError(f"configured guideline not found: {guideline}")
    return config


def create_config(
    name: str,
    layout: LayoutMode,
    main: str = "artifact.html",
    watch: list[str] | None = None,
    ignore: list[str] | None = None,
    port: int = DEFAULT_PORT,
    output_path: Path | None = None,
    template: str | None = None,
    content: str | None = None,
    guideline: str | None = None,
) -> Path:
    target = output_path if output_path is not None else Path.cwd() / DEFAULT_CONFIG_NAME
    if target.exists():
        raise FileExistsError(f"{target} already exists")
    artifact: dict[str, Any] = {"layout": layout, "main": main}
    if template is not None or content is not None:
        artifact["template"] = template
        artifact["content"] = content
    config = Config.from_dict(
        {
            "artifacts": {name: artifact},
            **({"guideline": guideline} if guideline is not None else {}),
            "watch": list(watch) if watch is not None else list(DEFAULT_WATCH),
            "ignore": list(ignore) if ignore is not None else [],
            "port": port,
        },
        config_path=target,
    )
    for guideline_file in get_guideline_files(config):
        if not guideline_file.is_file():
            raise FileNotFoundError(f"configured guideline not found: {guideline_file}")
    target.write_text(yaml.safe_dump(config.to_dict(), sort_keys=False), encoding="utf-8")
    return target


_RESERVED_NAMES = {"con", "prn", "aux", "nul", *(f"com{n}" for n in range(1, 10)), *(f"lpt{n}" for n in range(1, 10))}


def cannot_name_an_artifact(alias: str) -> bool:
    """Whether alias, which becomes a folder name, is empty, `.` or `..`, holds a separator,
    a character Windows refuses in a file name (`: * ? " < > |`), a control, format or
    line-separator character, passes the 255 bytes a file name may hold, ends in a dot or a
    space, or is a name Windows reserves."""
    return (not alias or alias in (".", "..") or any(c in alias for c in '/\\:*?"<>|')
            or len(alias_file_name(alias).encode("utf-8")) > 255
            or any(unicodedata.category(c)[0] == "C" or unicodedata.category(c) in ("Zl", "Zp") for c in alias)
            or alias[-1] in ". " or alias.split(".")[0].rstrip(" ").casefold() in _RESERVED_NAMES)


def write_bytes_atomically(path: Path, data: bytes, mode_from: Path | None = None) -> None:
    """Write data to path through a temporary file in its folder, synced, then renamed over it
    and the folder synced. A symlink is written through to its target, and the mode of the
    file replaced (or of mode_from) is kept."""
    target = Path(os.path.realpath(path))
    handle, temp = tempfile.mkstemp(prefix=f"{target.name}.", suffix=".tmp", dir=target.parent)
    try:
        with os.fdopen(handle, "wb") as stream:
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
        source = target if target.exists() else mode_from
        if source is not None and source.exists():
            shutil.copymode(source, temp)
        else:
            umask = os.umask(0)
            os.umask(umask)
            os.chmod(temp, 0o666 & ~umask)
        shared_file.replace(temp, target)
    except BaseException:
        # Windows refuses this too while another program has the file open, and the error to tell is the first.
        with contextlib.suppress(PermissionError):
            Path(temp).unlink(missing_ok=True)
        raise
    with contextlib.suppress(OSError):
        folder = os.open(target.parent, os.O_RDONLY)
        try:
            os.fsync(folder)
        finally:
            os.close(folder)


def _with_entry(text: str, alias: str, artifact: dict[str, Any]) -> str | None:
    """text with the artifact added as the last entry of its block-style `artifacts:` mapping,
    every other byte as it was, or None when that cannot be done safely."""
    lines = text.splitlines(keepends=True)
    heads = [i for i, line in enumerate(lines) if re.match(r"artifacts\s*:\s*(#.*)?$", line.rstrip("\r\n"))]
    if len(heads) != 1:
        return None
    last, indent = heads[0], None
    for i in range(heads[0] + 1, len(lines)):
        line = lines[i].rstrip("\r\n")
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        if not line[0].isspace():
            break
        if indent is None:
            indent = line[:len(line) - len(line.lstrip())]
            if "\t" in indent:
                return None
        last = i
    if indent is None:
        return None
    # A comment indented under the last entry is that entry's; the new entry goes after it.
    while last + 1 < len(lines) and lines[last + 1][:1].isspace() and lines[last + 1].lstrip().startswith("#"):
        last += 1
    ending = (lines[last][len(lines[last].rstrip("\r\n")):]) or next(
        (line[len(line.rstrip("\r\n")):] for line in lines if line.endswith("\n")), "\n")
    entry = yaml.safe_dump({alias: artifact}, sort_keys=False, allow_unicode=True, default_flow_style=False)
    added = "".join(indent + line + ending for line in entry.splitlines())
    if not lines[last].endswith("\n"):
        lines[last] += ending
    lines.insert(last + 1, added)
    return "".join(lines)


def config_with_artifact(config_path: Path, alias: str, artifact: dict[str, Any], port: int = DEFAULT_PORT) -> str:
    """The text of the config at config_path with an artifact added, or of a new config when there
    is none; an artifact the project cannot take raises ValueError.

    An existing config gets the entry as new lines under its `artifacts:` block and keeps every other byte
    (a config whose artifacts are not in block style is written whole instead, losing its
    comments). Each of the artifact's files sits strictly inside the project folder, in a
    folder of its own: not the project folder, `artifacts/` itself or another artifact's
    folder, whatever the case of the name or the `..` in the path. An alias is a folder name.
    """
    if cannot_name_an_artifact(alias):
        raise ValueError(f"{alias!r} cannot name an artifact; give a name")
    config_path = Path(config_path)
    text = None
    if config_path.exists():
        text = config_path.read_bytes().decode("utf-8")
        try:
            data = yaml.safe_load(text)
        except yaml.YAMLError as error:
            raise ValueError(f"{config_path} is not valid YAML: {error}") from error
        if not isinstance(data, dict):
            raise ValueError(f"{config_path} must contain a YAML mapping")
        artifacts = data.get("artifacts")
        if not isinstance(artifacts, dict):
            raise ValueError("artifacts must be a non-empty mapping")
        if any(nfc(str(existing)) == nfc(alias) for existing in artifacts):
            raise ValueError(f"artifact {alias!r} already exists")
        data = {**data, "artifacts": {**artifacts, alias: artifact}}
    else:
        data = {"artifacts": {alias: artifact}, "watch": list(DEFAULT_WATCH), "ignore": [], "port": port}
    config = Config.from_dict(data, config_path=config_path.resolve())
    root = config_path.resolve().parent

    def folders(entry: ArtifactConfig) -> set[str]:
        return {nfc(str(resolve_on_disk(root, name).resolve().parent)).casefold()
                for name in (entry.main, entry.content, entry.received, entry.file) if name is not None}

    forbidden = {nfc(str(root)).casefold(), nfc(str(root / "artifacts")).casefold()}
    mine = folders(config.artifacts[alias])
    if mine & forbidden:
        raise ValueError(f"artifact {alias!r} needs a folder of its own inside {root}, not the project "
                         f"folder or artifacts/ itself")
    for other, entry in config.artifacts.items():
        if other != alias and mine & folders(entry):
            raise ValueError(f"artifacts {other!r} and {alias!r} keep their files in one folder. "
                             f"Give each artifact a folder of its own for its content and main files")
    if text is None:
        out = yaml.safe_dump(config.to_dict(), sort_keys=False, allow_unicode=True)
    else:
        out = _with_entry(text, alias, artifact)
        if out is not None and yaml.safe_load(out) != data:
            out = None
        if out is None:
            if re.search(r"(?m)(^|\s)#", text):
                raise ValueError(f"{config_path} holds comments, and its artifacts cannot take a new entry without "
                                 "writing the whole file again, which loses them: write artifacts: in block style, "
                                 "one entry under another, or add the entry by hand")
            out = yaml.safe_dump(data, sort_keys=False, allow_unicode=True)
    return out


def add_artifact(config_path: Path, alias: str, artifact: dict[str, Any], port: int = DEFAULT_PORT) -> Path:
    """Write the config at config_path with the artifact added, as config_with_artifact gives it;
    nothing is written when that refuses it."""
    config_path = Path(config_path)
    out = config_with_artifact(config_path, alias, artifact, port)
    config_path.parent.mkdir(parents=True, exist_ok=True)
    write_bytes_atomically(config_path, out.encode("utf-8"))
    return config_path


def _entry_at(lines: list[str], alias: str) -> tuple[int, int] | None:
    """The first line of the entry *alias* of a block-style `artifacts:` mapping and the line after
    its last, or None when it is not written that way."""
    heads = [i for i, line in enumerate(lines) if re.match(r"artifacts\s*:\s*(#.*)?$", line.rstrip("\r\n"))]
    if len(heads) != 1:
        return None
    key = yaml.safe_dump({alias: {"x": 0}}, sort_keys=False, allow_unicode=True).splitlines()[0]
    start = end = None
    for i in range(heads[0] + 1, len(lines)):
        line = lines[i].rstrip("\r\n")
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        if not line[0].isspace():
            break
        indent = len(line) - len(line.lstrip())
        if start is None and line.lstrip() == key:
            start, depth = i, indent
        elif start is not None and end is None and indent <= depth:
            end = i
    if start is None:
        return None
    if end is None:
        end = start + 1
        while end < len(lines) and lines[end].strip() and lines[end][0].isspace() and (
                len(lines[end]) - len(lines[end].lstrip()) > depth):
            end += 1
    return start, end


def _without_entry(text: str, alias: str) -> str | None:
    """text with the entry *alias* of its block-style `artifacts:` mapping taken out, every other
    byte as it was, or None when that cannot be done safely."""
    lines = text.splitlines(keepends=True)
    found = _entry_at(lines, alias)
    return None if found is None else "".join(lines[:found[0]] + lines[found[1]:])


def with_file(text: str, alias: str, file: str | None) -> str:
    """The config *text* with the artifact *alias* edited in *file*, one line added to its entry, or
    with None that line taken out: every other byte as it was. A config not written in block style is
    written whole; one that holds comments then is refused (ValueError), as add_artifact refuses it."""
    data = yaml.safe_load(text)
    actual = next(key for key in data["artifacts"] if nfc(str(key)) == nfc(alias))
    entry = {key: value for key, value in data["artifacts"][actual].items() if key != "file"}
    if file is not None:
        entry["file"] = file
    expected = {**data, "artifacts": {**data["artifacts"], actual: entry}}
    lines = text.splitlines(keepends=True)
    if (found := _entry_at(lines, actual)) is not None:
        start, end = found
        block = [line for line in lines[start:end] if not re.match(r"\s*file\s*:", line)]
        if file is not None:
            first = next(line for line in block[1:] if line.strip() and not line.lstrip().startswith("#"))
            # After the entry's last key: comments and empty lines under it stay under it.
            last = max(i for i, line in enumerate(block) if line.strip() and not line.lstrip().startswith("#"))
            if not block[last].endswith("\n"):
                block[last] += "\n"
            ending = block[last][len(block[last].rstrip("\r\n")):]
            value = yaml.safe_dump({"file": file}, allow_unicode=True, width=2**20).strip()
            block.insert(last + 1, first[:len(first) - len(first.lstrip())] + value + ending)
        out = "".join(lines[:start] + block + lines[end:])
        with contextlib.suppress(yaml.YAMLError):
            if yaml.safe_load(out) == expected:
                return out
    if re.search(r"(?m)(^|\s)#", text):
        raise ValueError(f"{DEFAULT_CONFIG_NAME} holds comments, and the entry of {actual!r} cannot be changed without "
                         "writing the whole file again, which loses them: write artifacts: in block style, one entry "
                         "under another")
    return yaml.safe_dump(expected, sort_keys=False, allow_unicode=True)


def remove_artifact(config_path: Path, alias: str, folder: Path) -> bool:
    """Take the artifact *alias* out of the config at config_path when its files are in *folder*,
    as an import that did not finish leaves it, keeping every other byte; whether it did. The
    config's other entries, however written, stay."""
    config_path = Path(config_path)
    text = config_path.read_bytes().decode("utf-8")
    data = yaml.safe_load(text)
    artifacts = data.get("artifacts") if isinstance(data, dict) else None
    actual = next((key for key in artifacts if nfc(str(key)) == nfc(alias)), None) if isinstance(artifacts, dict) else None
    entry = artifacts.get(actual) if actual is not None else None
    if not isinstance(entry, dict) or not isinstance(entry.get("content"), str):
        return False
    root = config_path.resolve().parent
    if nfc(str(resolve_on_disk(root, entry["content"]).resolve().parent)) != nfc(str(Path(folder).resolve())):
        return False
    rest = {key: value for key, value in artifacts.items() if key != actual}
    expected = {**data, "artifacts": rest}
    out = _without_entry(text, actual)
    if out is None or yaml.safe_load(out) != expected:
        out = yaml.safe_dump(expected, sort_keys=False, allow_unicode=True)
    write_bytes_atomically(config_path, out.encode("utf-8"))
    return True


def get_project_dir(config: Config) -> Path:
    if config.config_path is None:
        raise ValueError("configuration has no file path")
    return config.config_path.parent


def _resolve_alias_key(config: Config, alias: str) -> str:
    if alias in config.artifacts:
        return alias
    wanted = nfc(alias)
    for key in config.artifacts:
        if nfc(key) == wanted:
            return key
    raise KeyError(alias)


def get_main_file(config: Config, alias: str) -> Path:
    key = _resolve_alias_key(config, alias)
    return resolve_on_disk(get_project_dir(config), config.artifacts[key].served().main)


def get_content_file(config: Config, alias: str) -> Path | None:
    key = _resolve_alias_key(config, alias)
    content = config.artifacts[key].served().content
    return None if content is None else resolve_on_disk(get_project_dir(config), content)


def alias_file_name(alias: str) -> str:
    """The alias as a file name. A slash, which no file name holds, is written %2F, and a
    percent sign %25, so no two aliases share a file."""
    return alias.replace("%", "%25").replace("/", "%2F")


def find_alias(config: Config, name: str) -> str:
    """The alias of the artifact a name gives: the alias itself, or the path of the
    artifact's main or content file, relative to the project folder or absolute, those of the
    page a file was made from included."""
    if name in config.artifacts:
        return name
    wanted = nfc(name)
    for alias in config.artifacts:
        if nfc(alias) == wanted:
            return alias
    path = resolve_on_disk(get_project_dir(config), name).resolve()
    norm_path = nfc(str(path))
    for alias in config.artifacts:
        artifact = config.artifacts[alias]
        kept = [resolve_on_disk(get_project_dir(config), name) for name in (artifact.main, artifact.content) if name]
        files = (get_main_file(config, alias), get_content_file(config, alias), *kept)
        if any(norm_path == nfc(str(file.resolve())) for file in files if file is not None):
            return alias
    raise ValueError(f"unknown artifact: {name}. The artifacts are {', '.join(map(repr, config.artifacts))}")


def artifact_address(alias: str) -> str:
    """Where the review server serves the artifact, its alias written as one path segment."""
    return f"/artifacts/{quote(alias, safe='')}"


_REQUIRED_FILE = {"templates": "build.py", "guidelines": "GUIDELINE.md"}


def _roots(kind: str) -> dict[str, Path]:
    """The folders entries of kind ("templates" or "guidelines") come from. A name found
    in the user folder is used instead of the built-in one of the same name."""
    return {"built_in": Path(__file__).resolve().parent.parent / kind, "user": USER_CONFIG_DIR / kind}


def list_choices(kind: str) -> dict[str, Any]:
    """Each source folder of kind with its entries (None when the folder is missing), the
    source each name resolves to, and entries without their required file."""
    choices: dict[str, Any] = {}
    used: dict[str, str] = {}
    incomplete: list[str] = []
    for source, root in _roots(kind).items():
        entries = (sorted(path.name for path in root.iterdir()
                          if path.is_dir() and not path.name.startswith((".", "_")))
                   if root.is_dir() else None)
        choices[source] = {"dir": str(root), "entries": entries}
        for name in entries or []:
            used[name] = source          # the user folder comes second and wins, as in lookup
            if not (root / name / _REQUIRED_FILE[kind]).is_file():
                incomplete.append(f"{source}/{name}")
    return {**choices, "used": used, "incomplete": incomplete}


def _guideline_folder(name: str) -> Path:
    roots = _roots("guidelines")
    return roots["user"] / name if (roots["user"] / name).is_dir() else roots["built_in"] / name


def _guideline_file(folder: Path) -> Path:
    """The rules in a guideline's folder, which may be a link to a Claude skill's SKILL.md."""
    return (folder / "GUIDELINE.md").resolve()


def _extended_name(path: Path) -> str | None:
    """The guideline a file extends, from front matter it opens with:
    a `---` line, `extends: <name>`, and a closing `---` line. Other keys are left alone."""
    text = path.read_text(encoding="utf-8")
    if not text.startswith("---\n"):
        return None
    end = text.find("\n---\n", 3)
    if end < 0:
        raise ValueError(f"{path}: front matter has no closing ---")
    front = yaml.safe_load(text[4:end]) or {}
    # A Claude skill's SKILL.md opens with its own name and description, and a guideline
    # folder may hold a link to one: keys other than extends are left alone.
    if not isinstance(front, dict):
        raise ValueError(f"{path}: front matter must be keys and values")
    name = front.get("extends")
    if name is not None and not (isinstance(name, str) and re.fullmatch(r"[A-Za-z0-9_-]+", name)):
        raise ValueError(f"{path}: extends must name a guideline directory")
    return name


def _guideline_chain(name: str) -> list[Path]:
    """The folders of the guideline called name and of every guideline it extends, base
    first, so an agent reads the general rules before the ones that add to or override them."""
    folders: list[Path] = []
    while name is not None:
        folder = _guideline_folder(name)
        if folder in folders:
            raise ValueError(f"guideline {name} extends itself")
        folders.insert(0, folder)
        path = _guideline_file(folder)
        if not path.is_file():
            break
        name = _extended_name(path)
    return folders


def get_guideline_files(config: Config) -> list[Path]:
    """The configured guideline and every guideline it extends, base first."""
    return [_guideline_file(folder) for folder in _guideline_chain(config.guideline)] \
        if config.guideline is not None else []


# The neutral guideline of each layout. They share their principles and the numbers of
# the clauses they share, and each adds what only its kind of document has.
NEUTRAL = {"slides": "neutral-slides", "report": "neutral-report", "document": "neutral-document"}


def guideline_folders_for(config: Config, layout: str) -> list[Path]:
    """The folders of the guidelines an artifact of layout follows, base first. A chain whose
    last neutral guideline is another layout's is for that layout's documents, as a meeting
    guideline built on neutral-slides is for decks, and an artifact of this layout in the
    same project follows its own neutral guideline instead."""
    folders = _guideline_chain(config.guideline) if config.guideline is not None else []
    neutral = [folder.name for folder in folders if folder.name in NEUTRAL.values()]
    if neutral and neutral[-1] != NEUTRAL[layout]:
        return _guideline_chain(NEUTRAL[layout])
    return folders


def guideline_files_for(config: Config, layout: str) -> list[Path]:
    """The guideline files an artifact of layout follows, base first."""
    return [_guideline_file(folder) for folder in guideline_folders_for(config, layout)]


def get_template_dir(config: Config, alias: str) -> Path | None:
    template = config.artifacts[_resolve_alias_key(config, alias)].template
    return None if template is None else _template_dir(template)


def get_builder_dir(config: Config, alias: str) -> Path | None:
    """The template whose build.py makes the artifact's main file: its own, or for one edited in a
    file a document's, whose engine sets the page made from any Office file: its own when it is
    one, for the page to keep its faces, else the plain one."""
    own = get_template_dir(config, alias)
    if config.artifacts[_resolve_alias_key(config, alias)].file is None or (
            own is not None and template_layout(own) == "document"):
        return own
    return _template_dir(NEUTRAL["document"])


def _template_dir(template: str) -> Path:
    roots = _roots("templates")
    if (roots["user"] / template).is_dir():
        return roots["user"] / template
    return roots["built_in"] / template


def template_layout(directory: Path) -> str | None:
    """The layout a template builds, read from the engine its build.py imports (a template's
    build.py calls html_mcp_web.slides, .report or .document, templates/SKINS.md), or None when
    it names none or more than one."""
    try:
        text = (directory / "build.py").read_text(encoding="utf-8")
    except OSError:
        return None
    found = set(re.findall(r"^\s*(?:from|import)\s+html_mcp_web\.(slides|report|document)\b", text, re.M))
    return found.pop() if len(found) == 1 else None


def layout_mismatch(config: Config, alias: str, changed: str = "layout") -> str | None:
    """Why the artifact's template cannot build its layout, naming the fix, or None when it can
    or the template's layout cannot be told. *changed*, layout or template, is the one just set,
    which the fix keeps."""
    artifact = config.artifacts[_resolve_alias_key(config, alias)]
    directory = get_template_dir(config, alias)
    built = None if directory is None else template_layout(directory)
    if built is None or built == artifact.layout:
        return None
    fix = (f"artifacts.{alias}.layout {artifact.layout} artifacts.{alias}.template {NEUTRAL[artifact.layout]}"
           if changed == "layout" else
           f"artifacts.{alias}.layout {built} artifacts.{alias}.template {artifact.template}")
    return (f"artifact {alias!r} would be a {KIND_NAMES[artifact.layout]} (layout {artifact.layout}) built by the "
            f"template {artifact.template!r}, which makes a {KIND_NAMES[built]} (layout {built}). Set the layout "
            f"and a template of that layout together: html-mcp-web config {fix}. A {KIND_NAMES[artifact.layout]} "
            f"and a {KIND_NAMES[built]} write their content differently, so the content must be rewritten too, "
            f"as \"Change an artifact's kind\" in html_mcp_web/agent/init.md says")
