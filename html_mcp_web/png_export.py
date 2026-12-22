"""A project's artifacts printed into folders of png pages, from the shell.

The pages come from the print the review page's PDF export makes, through a server of the
command's own on a free loopback port. That server serves only what a print reads: the
artifact, the project files it loads and the review's print styles. It writes nothing into
the project and leaves the project's own review server, running or not, and its port alone.
"""

import asyncio
import re
import socket
import sys
from pathlib import Path

from aiohttp import web

from . import page_token
from .config import (
    Config,
    DuplicateNameError,
    alias_file_name,
    artifact_address,
    find_alias,
    get_content_file,
    get_main_file,
    get_project_dir,
)
from .pdf_export import print_artifact_pdf
from .server import artifact_html, page_pngs, project_file, static_file

STATIC_DIR = Path(__file__).parent / "static"


def print_app(config: Config) -> web.Application:
    project_dir = get_project_dir(config).resolve()
    # With page_token on, this server too answers only a request that carries the token, as the
    # browser that prints does (chrome.py).
    if config.page_token:
        page_token.ensure_token()
    app = web.Application(middlewares=[page_token.only_with_its_token(lambda: config.page_token)])

    async def artifact(request: web.Request) -> web.Response:
        try:
            alias = find_alias(config, request.match_info["alias"])
            main_file = get_main_file(config, alias).resolve()
        except DuplicateNameError as error:
            raise web.HTTPConflict(text=str(error)) from error
        except ValueError as error:
            raise web.HTTPNotFound(text=str(error)) from error
        body = artifact_html(main_file, config.artifacts[alias].layout, STATIC_DIR,
                             for_print=True)
        return web.Response(text=body, content_type="text/html", charset="utf-8",
                            headers={"Cache-Control": "no-store"})

    async def static(request: web.Request) -> web.FileResponse:
        return static_file(STATIC_DIR, request.match_info["name"])

    async def project(request: web.Request) -> web.FileResponse:
        return project_file(project_dir, request.match_info["path"])

    app.router.add_get("/artifacts/{alias}/artifact", artifact)
    app.router.add_get("/static/{name:.*}", static)
    app.router.add_get("/project/{path:.*}", project)
    return app


def unbuilt(config: Config, alias: str) -> bool:
    """Whether the artifact's content changed after its main file was last built from it.
    The review server builds it again when it next starts; this command prints the main
    file as it is."""
    content = get_content_file(config, alias)
    main = get_main_file(config, alias)
    return content is not None and content.is_file() and content.stat().st_mtime > main.stat().st_mtime


async def print_pages(config: Config, folders: dict[str, Path], dpi: int, gray: bool) -> dict[str, list[int]]:
    """Each artifact's pages as p1.png, p2.png and on in its folder, by alias."""
    runner = web.AppRunner(print_app(config))
    await runner.setup()
    listener = socket.socket()
    try:
        listener.bind(("127.0.0.1", 0))
        await web.SockSite(runner, listener).start()
        port = listener.getsockname()[1]
        written: dict[str, list[int]] = {}
        for alias, folder in folders.items():
            url = f"http://127.0.0.1:{port}{artifact_address(alias)}/artifact?print=1"
            # The print waits on the browser, and the browser on this loop's server.
            pdf = await asyncio.get_running_loop().run_in_executor(
                None, print_artifact_pdf, url, config.artifacts[alias].layout)
            folder.mkdir(parents=True, exist_ok=True)
            written[alias] = []
            for number, png in page_pngs(pdf, None, dpi, gray):
                (folder / f"p{number}.png").write_bytes(png)
                written[alias].append(number)
        return written
    finally:
        await runner.cleanup()
        listener.close()


def export(config: Config, names: list[str], out: Path, dpi: int, gray: bool) -> int:
    aliases = list(dict.fromkeys(find_alias(config, name) for name in names)) or list(config.artifacts)
    missing = [alias for alias in aliases if not get_main_file(config, alias).is_file()]
    if missing:
        for alias in missing:
            print(f"{alias}: {get_main_file(config, alias)} does not exist", file=sys.stderr)
        return 1
    for alias in aliases:
        if unbuilt(config, alias):
            print(f"{alias}: its content changed after {get_main_file(config, alias).name} was built, "
                  "and the pages show the last build", file=sys.stderr)
    # One artifact named fills the folder itself; otherwise each artifact has a folder of
    # its own in it, named by its alias.
    folders = {alias: out if len(aliases) == 1 and names else out / alias_file_name(alias)
               for alias in aliases}
    written = asyncio.run(print_pages(config, folders, dpi, gray))
    for alias, numbers in written.items():
        folder = folders[alias]
        print(f"{alias}: {len(numbers)} pages in {folder}")
        earlier = sorted((path for path in folder.glob("p*.png")
                          if (match := re.fullmatch(r"p(\d+)\.png", path.name)) and int(match[1]) not in numbers),
                         key=lambda path: int(path.stem[1:]))
        if earlier:
            print(f"{alias}: {folder} also holds {', '.join(path.name for path in earlier)} from an earlier render",
                  file=sys.stderr)
    return 0
