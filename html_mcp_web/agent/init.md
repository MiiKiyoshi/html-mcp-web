# Set up a folder for html review

The user said "do html init", or `listen` found no config. Set up review for the current MCP
session. Read setup paths from `setup_info()`, not from the shell's current directory. Its
startup directory is the setup directory, and the config belongs there. Configuration
discovery searches the MCP startup directory and its parents, never its subfolders. The
discovered config and an existing binding may differ. A successful binding is retained until
the MCP process is restarted.

A subfolder requested for the document belongs in main and content, which are resolved
relative to the config's directory and name files in it or its subfolders. A document outside
the startup directory is served by a config in a folder that holds both, found from the
startup directory as its parent. A project's artifacts are gathered in one folder the user
chooses, `artifacts/` by default, and each has a folder of its own in it named after the
artifact, `artifacts/<name>/`, holding its main, its content and its floorplan. Two artifacts
never keep their main or content in one folder: the configuration stops on it. Inspect first,
then ask the user the one question in section 2 before writing anything. Setup is complete only
when the current MCP connection resolves the intended document.

These steps set up the current MCP session. If the user explicitly requests setup for another
session, use that session's intended startup directory and report its verification status
separately.

## 1. Inspect (write nothing)

- Call `setup_info()` before connecting or writing. Inspect the startup directory, discovered
  config, and any existing binding. For the current session, use the startup directory as the
  setup directory. Keep a document's subfolder in its configured paths rather than moving the
  config there.
- Check the discovered config's path, configured artifacts, and port against the user's
  request. A missing main file alone does not mean the config belongs to another project.
  If the config belongs to the requested project, reuse it or make only the authorized
  changes. If it is in a parent directory and belongs to a different project, propose a
  config in the setup directory that takes precedence for this session without changing the
  parent config. If a config already exists in the setup directory, do not run init over it:
  add an artifact to it as section 7 says, and resolve any other requested change to that config
  first.
- HTML files already in the setup directory or the subfolder the user named: `ls *.html *.htm`.
- Port to recommend: the first free one from 8765 (`ss -ltn`, or `lsof -iTCP -sTCP:LISTEN -P -n` on macOS), also skipping the port in a
  `.tex-mcp-web.yaml` in this folder, since both tools default to 8765.
- List templates and guidelines from the same installation and user directories that the
  running MCP uses, as reported by `setup_info()`. Inspect each directory's absolute path and
  entries, including empty or missing directories, without showing this inventory to the user.
  For duplicate names, identify the effective user override. Mark entries whose required
  build.py or GUIDELINE.md is missing rather than silently falling back to the installed copy.

## 2. Confirm

Ask the user one question: what they are making. There are three kinds, and the kind settles
the layout, the template and the guideline:

| Kind | What the user gets | `--layout` | Template and guideline |
|---|---|---|---|
| Document | A4, one column, exports Word, Hangul and PDF | `document` | `neutral-document` |
| Slides | 16:9, exports PowerPoint | `slides` | `neutral-slides` |
| Paper | A4, two columns like a journal, exports PDF | `paper` (written `report` in the config) | `neutral-report` |

Recommend the kind the request implies. "report", "보고서", "proposal", "제안서", "memo",
"letter", "document", "문서", "white paper" and "백서" mean a document. Only "paper", "논문" or "two columns" mean a
paper. "slides", "deck", "presentation", "발표" and
"슬라이드" mean slides. With no such word, recommend a document. Say the kinds in the user's
language and in the order above, each with what it exports, as in the table.

Derive the rest and show it in the same message, so one answer settles everything: a short name
for the artifact taken from the request, `artifacts/` for the folder, the kind's template and
guideline, and the first free port found in section 1. The artifact's own folder is then
`<folder>/<name>/`. Ask, in the same breath, whether to use these defaults. A user who names
another value for any of them settles that value, and a settled value is not asked again. A
request to set up, such as "do html init" or "do it yourself", settles no kind: still ask.
Include available user templates and guidelines of the chosen kind only when they exist, as
alternatives beside the default; if a user copy replaces an included choice of the same name,
say only "uses your version" beside it.

Ask about the page token and sharing only when other people use this machine: when `who` lists
another account than the user's, or the machine is a server the user says others log in to.
Then ask whether to turn the page token on: with it on, the page opens only from a link
carrying a token that only this account can read; the link is needed once per browser, after
which the plain address works there as a bookmark. On Linux, ask after it which accounts of
this machine, if any, will work on the artifacts with the user, typed in plain chat. Sharing
lets those accounts open the page, comment and call the user's agent; the page then answers only
the user and them, and the page token is not used. A teammate who saves the source works in the
user's files as the user, so tell the user to share only with people they would let work in
their account. On a machine only the user logs in to, leave the token off and share nothing
without asking.

When your client has a tool that lets the user pick among options, ask the kind with it, the
recommended kind first, and put the derived defaults in the question. Without such a tool, ask
in one short message in the user's language and wait for the answer:

    What are you making?
      1. Document: A4, one column, exports Word, Hangul and PDF  (recommended)
      2. Slides: 16:9, exports PowerPoint
      3. Paper: A4, two columns like a journal, exports PDF
    Defaults for the rest: name talk, file artifacts/talk/content.html (to be created),
    port 8765 (http://localhost:8765). Use these?

Show whether the document file will be created or reused. Keep the config path, content and
build details and watch patterns out of the question. A port the user names must be free: if it
is taken, say so and recommend the first free one.

If a documented default is missing or unusable, check the installation, lookup paths, and
overrides before writing the configuration. If a problem remains, explain which choice is
unavailable and what decision is needed, without showing internal details unless that decision
requires them.

## 3. Write

Run the command named in the error that sent you here, with the MCP startup directory as its
working directory. Keep the document's subfolder in `--main` and `--content` instead of
running init from that subfolder. Changing the shell's working directory does not change the
MCP process's startup directory.

    html-mcp-web init --name <name> --layout <document|slides|paper> --main <file> --port <port> \
      [--template <name> --content <file>] [--guideline <name>]

For example, a document: `--name memo --layout document --main artifacts/memo/document.html
--template neutral-document --content artifacts/memo/content.html --guideline neutral-document`.
Slides: `--layout slides --main artifacts/talk/slides.html --template neutral-slides
--content artifacts/talk/content.html --guideline neutral-slides`. A paper: `--layout paper
--main artifacts/paper/report.html --template neutral-report --content
artifacts/paper/content.html --guideline neutral-report`. A new document or paper starts with a
one-page starter whose placeholders say what goes in each part, so the user sees the kind they
picked before anything is written; replace it with the user's content. init refuses a template
of another kind than `--layout`.

When the user turned the page token on, run this next, in the same directory:

    html-mcp-web config page_token true

When the user named accounts to share with, run this, with the names separated by commas:

    html-mcp-web config share <name>,<name>

## 4. Verify

Run `html-mcp-web config` from the MCP startup directory and confirm the selected config path
and values. Resolve main and content relative to that config's directory and confirm that they
point to the intended files and that those files exist.

Then call `guide()` for the intended artifact through the current MCP connection and confirm that
`edit_file` in its answer names the intended content file, or main when no template is used. A
successful init command or CLI config check alone does not establish this.

If this MCP process already connected successfully using a different config, restart the MCP
server process through the client and repeat the guide check. A tool call that found no config
or failed before binding does not by itself require a restart.

## 5. Tell the user

Report setup as ready only after the current MCP connection passes the guide check. Then
call `listen()` and follow its `how`, so that the user's first Call agent press reaches you
without anything more being said, and give the user the review page's address, or with the
page token on, the link that `html-mcp-web link` prints in the setup directory, to open once
in each browser. If restarting the MCP process remains necessary, say that the files are
prepared but this session is not ready yet, and state the remaining action. With the plugin, a
Claude Code session started in the folder later listens on its own.

For slides or a document, say too that **Edit** above the page lets them edit it themselves: the
first press asks, then makes a PowerPoint, Word or Hangul file from the page, and from then on that
file is what they and you edit. `guide()` then answers `edit_file: null` and names `read_document` and
`edit_document`, and an edit of the HTML content is shown nowhere. **Versions…** goes back to the HTML.
A paper has no Edit. Do not press it for them.

## 6. Change an artifact's kind

A user who picked the wrong kind, such as a paper where they wanted a document, asks to change
it. Running init again refuses an existing config, and the layout and the template are one
choice: `html-mcp-web config` refuses one without the other. The two kinds also write their
content differently, so the content is rewritten, not reconfigured:

1. Read the new kind's rules in full before writing: the new template's `README.md` and the new
   guideline's `GUIDELINE.md`, in the template and guideline folders `setup_info()` reports
   (`neutral-document`, `neutral-slides` or `neutral-report`).
2. Write the content in the new kind's format into a new content file in the artifact's folder.
   From a paper to a document: each `<section data-title="T">` becomes a heading `<h2>T</h2>`
   followed by its blocks, the `<title>` becomes the `h1`, `data-author` and `data-meta` become
   a paragraph under it, the abstract becomes a section, and references become a list. From a
   document to a paper: the reverse. To or from slides, rewrite the text page by page.
3. Set the layout, the template, the main file and the content file in one command, so the
   config is never left with a pair that does not build:

       html-mcp-web config artifacts.<name>.layout document artifacts.<name>.template neutral-document \
         artifacts.<name>.content artifacts/<name>/content.html artifacts.<name>.main artifacts/<name>/document.html

   Set the guideline to the new kind's when the project has only this artifact.
4. Call `guide()` and `layout()` again and confirm that `edit_file` names the new content file
   and that the build has no `build_error`. Keep the old files until the user has seen the new
   page, then remove them.

## 7. Add an artifact to an existing project

A project that is set up takes another artifact with `add`, run in the config's folder or below it.
Confirm the kind as section 2 says, unless the request names it, and take the name from the
request:

    html-mcp-web add --name <name> --layout <document|slides|paper> --template <name>

It makes `artifacts/<name>/` with a starter `content.html` and the page built from it, and adds the
artifact to the config. The other artifacts, the port and the guideline stay as they are. Give
`--content` and `--main`, relative to the config's folder, to keep the files elsewhere; a content
file that is already there is kept and built. `add` refuses a name the project already has, a
folder another artifact uses, and a template of another kind than `--layout`.

Then call `guide()` for the new artifact and confirm that `edit_file` names its content file. A
running review page shows the artifact without a restart.
