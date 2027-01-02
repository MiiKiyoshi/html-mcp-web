"""Command-line entry points for html-mcp-web."""

import argparse
import json
import os
import subprocess
import sys
from pathlib import Path

import yaml

from .config import (
    DEFAULT_CONFIG_NAME,
    KIND_DESCRIPTIONS,
    KIND_NAMES,
    LAYOUT_OF_KIND,
    NEUTRAL,
    Config,
    add_artifact,
    alias_file_name,
    config_with_artifact,
    create_config,
    find_config,
    get_guideline_files,
    get_content_file,
    get_main_file,
    get_template_dir,
    layout_mismatch,
    load_config,
    nfc,
    resolve_on_disk,
    template_layout,
)


def _build_main(builder: Path, content: Path, main: Path, project: Path | None = None) -> None:
    """Build *main* from *content* with the template's *builder*, reading image paths from
    *project* when given; a failed build raises ValueError."""
    # In UTF-8 mode, which the output is read in, as the server builds (server.py).
    result = subprocess.run([sys.executable, "-X", "utf8", str(builder), str(content), str(main)],
                            stdin=subprocess.DEVNULL, capture_output=True, encoding="utf-8",
                            errors="replace", timeout=120,
                            env=None if project is None else {**os.environ, "HTML_MCP_PROJECT": str(project)})
    if result.returncode:
        raise ValueError(f"template build failed: {(result.stderr or result.stdout).strip()}")


# The first page of a new document or paper: each part of the layout, with each placeholder
# saying what goes there, so the page shows what was picked before anything is written.
STARTERS = {layout: Path(__file__).resolve().parent / layout / "starter.html" for layout in ("document", "report")}


def _template_builder(config: Config, alias: str) -> Path | None:
    """The build.py of the template the new artifact names, which must make the artifact's layout,
    or None without a template."""
    artifact = config.artifacts[alias]
    folder = get_template_dir(config, alias)
    if folder is None:
        return None
    builder = folder / "build.py"
    if not builder.is_file():
        raise FileNotFoundError(f"template builder not found: {builder}")
    built = template_layout(folder)
    if built is not None and built != artifact.layout:
        kind = KIND_NAMES[artifact.layout]
        raise ValueError(f"the template {artifact.template!r} makes a {KIND_NAMES[built]} (layout {built}), not "
                         f"a {kind}: give --template {NEUTRAL[artifact.layout]} for a {kind}, or "
                         f"--layout {KIND_NAMES[built]} for this template")
    if get_main_file(config, alias).exists() and not get_content_file(config, alias).exists():
        raise ValueError("existing main file requires an existing template content file")
    return builder


def _create_files(config: Config, alias: str, builder: Path | None) -> None:
    """The new artifact's missing files: a starter for its source, and its main file built from
    that by *builder*. A file that is there stays as it is."""
    layout = config.artifacts[alias].layout
    main = get_main_file(config, alias)
    content = get_content_file(config, alias)
    source = content if content is not None else main
    main.parent.mkdir(parents=True, exist_ok=True)
    source.parent.mkdir(parents=True, exist_ok=True)
    if not source.exists():
        if content is not None and layout in STARTERS:
            document = STARTERS[layout].read_text(encoding="utf-8")
        elif content is not None:
            document = '''<!doctype html>
<meta charset="utf-8">
<title>Untitled</title>
<body data-author="" data-meta="">
<section data-title="Untitled">
  <p class="lead">Add your content here.</p>
</section>
</body>
'''
        else:
            width, height = ("1280px", "720px") if layout == "slides" else ("210mm", "297mm")
            document = f'''<!doctype html>
<html lang="en">
<head>
  <meta charset="utf-8">
  <title>Untitled</title>
  <style>
    body {{ margin: 0; font-family: sans-serif; }}
    .page {{ box-sizing: border-box; width: {width}; height: {height}; padding: 40px; }}
  </style>
</head>
<body>
  <main class="pages">
    <section class="page"><h1>Untitled</h1></section>
  </main>
</body>
</html>
'''
        with source.open("x", encoding="utf-8") as stream:
            stream.write(document)
    if builder is not None and not main.exists():
        _build_main(builder, content, main)


def cmd_init(args: argparse.Namespace) -> int:
    target = Path.cwd() / DEFAULT_CONFIG_NAME
    layout = LAYOUT_OF_KIND[args.layout]
    try:
        builder = None
        if args.template is not None and args.content is not None:
            builder = _template_builder(Config.from_dict({"artifacts": {args.name: {
                "layout": layout, "main": args.main, "template": args.template, "content": args.content,
            }}}, config_path=target), args.name)
        created = create_config(name=args.name, layout=layout, main=args.main, port=args.port, output_path=target,
                                template=args.template, content=args.content, guideline=args.guideline)
        _create_files(load_config(created), args.name, builder)
    except (OSError, ValueError, subprocess.TimeoutExpired) as error:
        print(str(error), file=sys.stderr)
        return 1
    print(created)
    return 0


def cmd_add(args: argparse.Namespace) -> int:
    """Add an artifact to the project found from here, with a starter for what it lacks."""
    config_path = find_config(Path.cwd())
    if config_path is None:
        print(f"{DEFAULT_CONFIG_NAME} was not found; html-mcp-web init sets a folder up with its first artifact",
              file=sys.stderr)
        return 1
    layout = LAYOUT_OF_KIND[args.layout]
    folder = f"artifacts/{alias_file_name(args.name)}"
    entry = {"layout": layout, "main": args.main or f"{folder}/{layout}.html"}
    if args.template is not None or args.content is not None:
        entry |= {"template": args.template, "content": args.content or f"{folder}/content.html"}
    try:
        # Refused before any file is made, and written to the config once the files are, so a review
        # server watching the project finds the artifact built and does not build it at the same time.
        config_with_artifact(config_path, args.name, entry)
        proposed = Config.from_dict({"artifacts": {args.name: entry}}, config_path=config_path.resolve())
        _create_files(proposed, args.name, _template_builder(proposed, args.name))
        add_artifact(config_path, args.name, entry)
    except (OSError, ValueError, subprocess.TimeoutExpired) as error:
        print(str(error), file=sys.stderr)
        return 1
    print(config_path)
    return 0


def cmd_import(args: argparse.Namespace) -> int:
    """Import a received file into the project found from here, or a new one here, and build it."""
    from .received.importer import NeedsConfirmation, import_file

    config_path = find_config(Path.cwd()) or Path.cwd() / DEFAULT_CONFIG_NAME

    def build(result: dict) -> None:
        # Built before the config names the artifact, so a review server watching the project
        # finds it built and does not build it at the same time.
        alias = result["alias"]
        config = Config.from_dict({"artifacts": {alias: result["entry"]}}, config_path=config_path.resolve())
        _build_main(get_template_dir(config, alias) / "build.py", get_content_file(config, alias),
                    get_main_file(config, alias), project=config_path.resolve().parent)

    try:
        received = resolve_on_disk(Path.cwd(), args.file)
        result = import_file(config_path.parent, config_path, received.read_bytes(), received.name, alias=args.name,
                             folder=args.folder, accept_loss=args.accept_loss, port=args.port, then=build)
    except KeyboardInterrupt:
        print("Interrupted; the import was undone and the project is as it was.", file=sys.stderr)
        return 130
    except NeedsConfirmation as asked:
        print("\n".join(asked.lines), file=sys.stderr)
        print("Run again with --accept-loss to import it.", file=sys.stderr)
        return 2
    except (OSError, ValueError, subprocess.TimeoutExpired) as error:
        print(str(error), file=sys.stderr)
        return 1
    for line in result["report"]:
        print(line)
    print(result["config"])
    return 0


def _parse_list(value: str) -> list[str]:
    return [item.strip() for item in value.split(",") if item.strip()]


def cmd_config(args: argparse.Namespace) -> int:
    config = load_config()
    if config.config_path is None:
        print(f"{DEFAULT_CONFIG_NAME} was not found", file=sys.stderr)
        return 1
    if args.key is None:
        print(config.config_path)
        print(json.dumps(config.to_dict(), ensure_ascii=False, indent=2))
        return 0
    if len(args.more) % 2:
        print("config sets a key to a value, or several keys each followed by its value", file=sys.stderr)
        return 1
    data = config.to_dict()
    # Written only when set otherwise, and read and set like the keys always written.
    data.setdefault("page_token", False)
    data.setdefault("banned_words", True)
    data.setdefault("share", None)
    data.setdefault("node", None)
    data.setdefault("frame_hosts", [])
    # Several keys are set together, as an artifact's layout and template, which are checked as a pair.
    pairs = [(args.key, args.value), *zip(args.more[::2], args.more[1::2])]
    resolved_pairs: list[tuple[list[str], str | None]] = []
    for key, value in pairs:
        parts = key.split(".")
        target = data
        resolved_parts: list[str] = []
        for index, part in enumerate(parts[:-1]):
            lookup = part
            if index == 1 and resolved_parts == ["artifacts"] and lookup not in target:
                lookup = next((existing for existing in target if nfc(existing) == nfc(part)), part)
            if lookup not in target or not isinstance(target[lookup], dict):
                print(f"unknown configuration key: {key}", file=sys.stderr)
                return 1
            resolved_parts.append(lookup)
            target = target[lookup]
        leaf = parts[-1]
        if len(parts) == 2 and resolved_parts == ["artifacts"] and leaf not in target:
            leaf = next((existing for existing in target if nfc(existing) == nfc(leaf)), leaf)
        if leaf not in target and not (key == "guideline" and value is not None):
            print(f"unknown configuration key: {key}", file=sys.stderr)
            return 1
        resolved_parts.append(leaf)
        resolved_pairs.append((resolved_parts, value))
        if value is None:
            value = target[leaf]
            print(json.dumps(value, ensure_ascii=False) if isinstance(value, list) else value)
            return 0
        if key in {"watch", "ignore", "share", "frame_hosts"}:
            target[leaf] = _parse_list(value)
        elif key == "port":
            target[leaf] = int(value)
        elif key in {"page_token", "banned_words"}:
            if value not in ("true", "false"):
                print(f"{key} is true or false", file=sys.stderr)
                return 1
            target[leaf] = value == "true"
        elif len(resolved_parts) == 3 and resolved_parts[0] == "artifacts" and leaf == "layout":
            # A person may name the two-column layout by what it is, a paper.
            target[leaf] = LAYOUT_OF_KIND.get(value, value)
        else:
            target[leaf] = value
    validated = Config.from_dict(data, config.config_path)
    missing = [path for path in get_guideline_files(validated) if not path.is_file()]
    if missing:
        print(f"configured guideline not found: {missing[0]}", file=sys.stderr)
        return 1
    # An artifact's layout and the template that builds it are one choice: a template of another
    # layout fails at the next save, while the page keeps showing the last build.
    for resolved_parts, _ in resolved_pairs:
        if len(resolved_parts) == 3 and resolved_parts[0] == "artifacts" and resolved_parts[2] in ("layout", "template") \
                and resolved_parts[1] in validated.artifacts:
            wrong = layout_mismatch(validated, resolved_parts[1], changed=resolved_parts[2])
            if wrong is not None:
                print(wrong, file=sys.stderr)
                return 1
    config.config_path.write_text(yaml.safe_dump(validated.to_dict(), sort_keys=False), encoding="utf-8")
    print(config.config_path)
    return 0


def cmd_link(args: argparse.Namespace) -> int:
    """The page's address, to open or bookmark: with page_token on, the link with the token,
    which a browser opens once and then keeps."""
    from .page_token import link

    config = load_config()
    print(link(config.port, config.page_token))
    return 0


def install_office(args: argparse.Namespace) -> int:
    """Keep a bundle of ONLYOFFICE's editors, and the fonts for it, where the server looks for them."""
    from .native import editors, office

    if args.bundle is None:
        print("editors office takes the bundle's folder and then the fonts'", file=sys.stderr)
        return 1
    try:
        print(office.install(args.bundle, args.fonts))
    except (editors.EditorsError, OSError) as error:
        print(error, file=sys.stderr)
        return 1
    return 0


def cmd_editors(args: argparse.Namespace) -> int:
    """Install the editors bundle editors.json names, or say where it is."""
    from .native import editors

    if args.action == "office":
        return install_office(args)
    found = editors.installed()
    if args.action == "path":
        if found is None:
            print("the editors are not installed; run html-mcp-web editors fetch", file=sys.stderr)
            return 1
        print(found)
        return 0
    if found is None:
        shown = sys.stderr.isatty()

        def progress(done: int, total: int) -> None:
            if shown:
                whole = f" of {total / 2**20:.0f}" if total else ""
                print(f"\rdownloading the editors: {done / 2**20:.0f}{whole} MB", end="", file=sys.stderr, flush=True)

        try:
            found = editors.fetch(progress)
        except (editors.EditorsError, OSError) as error:
            print(("\n" if shown else "") + str(error), file=sys.stderr)
            return 1
        if shown:
            print(file=sys.stderr)
    config_path = find_config(Path.cwd())
    try:
        config_node = load_config(config_path).node if config_path is not None else None
    except (OSError, ValueError):
        config_node = None
    if editors.node(config_node) is None:
        print("Node 20.16 or later was not found, so received files open in the Read view only; install it, "
              "or name it as node: in .html-mcp-web.yaml", file=sys.stderr)
    print(found)
    return 0


def cmd_render(args: argparse.Namespace) -> int:
    from .png_export import export

    if not 36 <= args.dpi <= 300:
        print("--dpi must be in 36..300", file=sys.stderr)
        return 1
    try:
        given = (resolve_on_disk(Path.cwd(), Path(args.project).expanduser()).resolve()
                 if args.project is not None else None)
        config = load_config(given / DEFAULT_CONFIG_NAME if given is not None and given.is_dir() else given)
        return export(config, args.artifact, Path(args.out).expanduser().resolve(), args.dpi, args.gray)
    except (FileNotFoundError, ValueError) as error:
        print(str(error), file=sys.stderr)
        return 1


def cmd_mcp(args: argparse.Namespace) -> int:
    if args.check:
        from .mcp_server import check

        tools = check(Path.cwd())
        print(f"html-mcp: {len(tools)} tools ({', '.join(tools)})")
        return 0
    from .shared import relay

    if not args.child:
        return relay.run(Path(__file__).resolve().parent)
    relay.relayed = True
    from .mcp_server import main as run_mcp

    run_mcp(Path.cwd())
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="html-mcp-web")
    subcommands = parser.add_subparsers(dest="command")

    init = subcommands.add_parser("init", help="set up a folder for review with its first artifact")
    init.add_argument("--name", required=True, help="the artifact's name, which the review page's tab and the tools use")
    init.add_argument("--layout", required=True, choices=["document", "slides", "paper", "report"],
                      help="what the artifact is: " + "; ".join(
                          f"{KIND_NAMES[key]} {KIND_DESCRIPTIONS[key].split(' ', 1)[1]}" for key in KIND_DESCRIPTIONS)
                      + ". The config writes a paper as report, which --layout also takes")
    init.add_argument("--main", default="artifact.html")
    init.add_argument("--port", type=int, default=8765)
    init.add_argument("--template", help="template directory name; --content is then required")
    init.add_argument("--content", help="content file the template compiles into --main")
    init.add_argument("--guideline", help="guideline name, from ~/.config/html-mcp-web/guidelines or the built-in guidelines")
    init.set_defaults(handler=cmd_init)

    added = subcommands.add_parser("add", help="add an artifact to a project that is set up, with a starter file")
    added.add_argument("--name", required=True, help="the new artifact's name")
    added.add_argument("--layout", required=True, choices=["document", "slides", "paper", "report"],
                       help="what the artifact is, as for init")
    added.add_argument("--template", help="template directory name; without it the main file is written by hand")
    added.add_argument("--content", help="content file the template compiles into --main, relative to the config's "
                                         "folder; artifacts/<name>/content.html by default")
    added.add_argument("--main", help="relative to the config's folder; slides.html, document.html or report.html in "
                                      "artifacts/<name>/ by default")
    added.set_defaults(handler=cmd_add)

    received = subcommands.add_parser(
        "import", help="make a document artifact from a received .docx, .hwpx, .pptx or .hwp, which exports back "
                       "changing only what was edited")
    received.add_argument("file")
    received.add_argument("--name", help="the artifact's name; the file's name without its extension by default")
    received.add_argument("--folder", help="the artifact's folder in the project; artifacts/<name> by default")
    received.add_argument("--accept-loss", action="store_true",
                          help="import an .hwp, which is converted to .hwpx, once its losses are read")
    received.add_argument("--port", type=int, default=8765, help="the port of a project created here")
    received.set_defaults(handler=cmd_import)

    config = subcommands.add_parser(
        "config", help="show the config, a key's value, or set keys: several key value pairs are set together, "
                       "as an artifact's layout and template, which must be of one kind")
    config.add_argument("key", nargs="?")
    config.add_argument("value", nargs="?")
    config.add_argument("more", nargs="*", help="more keys, each followed by its value")
    config.set_defaults(handler=cmd_config)

    link = subcommands.add_parser("link", help="print the page's address, with its token when page_token is on")
    link.set_defaults(handler=cmd_link)

    editors = subcommands.add_parser(
        "editors", help="install the editors received Word, Hangul and PowerPoint files open in, or print where they are")
    editors.add_argument("action", choices=["fetch", "path", "office"],
                         help="fetch downloads, checks and keeps the pinned bundle once; path prints its folder; "
                              "office keeps a copy of an ONLYOFFICE bundle and its fonts, which Word and PowerPoint "
                              "files then open in")
    editors.add_argument("bundle", nargs="?", type=Path, help="for office: the bundle's folder")
    editors.add_argument("fonts", nargs="?", type=Path, help="for office: the fonts' folder")
    editors.set_defaults(handler=cmd_editors)

    render = subcommands.add_parser(
        "render", help="print a project's artifacts into folders of png pages, the project left as it was")
    render.add_argument("project", nargs="?",
                        help="the project folder or its .html-mcp-web.yaml; by default the one found from here")
    render.add_argument("--artifact", action="append", default=[],
                        help="an artifact's alias or file, again for another; every artifact by default")
    render.add_argument("--out", required=True,
                        help="the folder the pages go into as p1.png, p2.png and on, or, for more than "
                             "one artifact, a folder in it for each, named by its alias")
    render.add_argument("--dpi", type=int, default=96, help="pixels to the inch, 96 by default")
    render.add_argument("--gray", action="store_true", help="grayscale instead of colour")
    render.set_defaults(handler=cmd_render)

    mcp = subcommands.add_parser("mcp")
    mcp.add_argument("--check", action="store_true",
                     help="build the server and list its tools instead of serving, so a "
                          "broken install is found before it is registered")
    mcp.add_argument("--child", action="store_true",
                     help="serve here; without it the server runs as a child that an update replaces")
    mcp.set_defaults(handler=cmd_mcp)
    return parser


def main(argv: list[str] | None = None) -> int:
    values = list(sys.argv[1:] if argv is None else argv)
    parser = build_parser()
    if not values:
        parser.print_help()
        return 0
    args = parser.parse_args(values)
    return args.handler(args)


def main_mcp(argv: list[str] | None = None) -> int:
    values = list(sys.argv[1:] if argv is None else argv)
    return main(["mcp", *values])


# Run as a module, `python -m html_mcp_web.cli mcp`, the server holds no program file of its own,
# which Windows would keep an update from replacing (INSTALL.md).
if __name__ == "__main__":
    sys.exit(main())
