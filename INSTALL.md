# Installing html-mcp-web

This file is for the agent the user asked to install html-mcp-web. Fetch it with
`curl -fsSL`, since a summarizing fetch drops the commands. Inspect first, show one summary,
install after the user agrees. On a machine that already has it, the same steps update it.

The commands are written for a POSIX shell. On Windows, run them in Git Bash, which is the
shell Claude Code itself uses there, and write `Scripts` where the commands say `bin`.

## 1. Inspect (change nothing)

- Python 3.10 or newer (the `mcp` package has no release for older ones): `python3 --version`.
  When older, `command -v python3.13 python3.12 python3.11 python3.10`, or `py -0p` on Windows.
  None: stop and tell the user. Use the one found as `python3` below. On Windows, that is
  `py -3.13` or the full path of a Python from python.org or winget, not the `python3` in a
  `WindowsApps` folder, which only opens the Microsoft Store.
- Chrome: `command -v google-chrome google-chrome-stable chromium chromium-browser microsoft-edge`.
  On macOS also `/Applications/Google Chrome.app`, `Chromium.app` or `Microsoft Edge.app`. On
  Windows also `C:\Program Files\Google\Chrome\Application\chrome.exe`, or Microsoft Edge,
  `C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe`, which every Windows has.
  The server takes Chrome, else Chromium, else Edge. Record the directory of the one found,
  unless it is one of the places named here, where the server finds it by itself. Missing:
  offer to install Chrome.
- Node 20.16 or newer, or 22.3 or newer: `node --version`. Missing or older: offer to install it.
- Install directory: `$HOME/.local/share/html-mcp-web`, unless the user named another.
  Note whether it already holds a checkout. The checkout stays: its templates and guidelines are read from it.
- Agents: `command -v claude` and `command -v codex`. Register with each one found.
- Existing registration: `claude mcp get html-mcp`, `codex mcp get html-mcp`. Note a
  command path that differs from the one below. `claude plugin list` shows whether the
  `html-mcp` plugin is already installed, in which case its install below is skipped.

## 2. Confirm

Show one summary, in the user's language: install directory (new or update), Python,
Chrome and Node (found, or offered), the editors download, the agents to register with, and any
existing registration that will be replaced.
Registration is user-level, available in every folder. Do not ask about scope. Ask once.

When Chrome is offered, give both outcomes so the user can choose:

- Install: `layout()` and `image()`, with which the agent checks the pages it edits, PDF,
  PPTX, DOCX and HWPX export, and building a report or a document, whose pages are set in
  Chrome, work. On Debian or Ubuntu, Chrome is installed for the whole system from Google's
  package, which needs administrator rights and adds Google's package repository to the
  system's sources.
- Decline: the review page, comments, editing and building a deck work. `layout()`,
  `image()`, PDF, PPTX, DOCX and HWPX export and building a report or a document do not,
  since all of them render the pages in a headless Chrome, until it is installed.

When Node is offered, give both outcomes:

- Install: a received Word, Hangul or PowerPoint file is edited in place, by the agent now and in its own
  editor on the page, and its tracked changes and comments are listed there to decide and answer.
  The editors are one download of about 76 MB, fetched once into the user's cache, checked
  against the sha256 html-mcp-web pins, and used offline from then on.
- Decline: a received file opens in the Read view only, and the agent cannot edit it.

## 3. Install

On Windows, if step 1 found a registration that runs `html-mcp.exe`, do step 4 first, ask the
user to restart the agent, and come back to this step after the restart. Windows locks a
program's file while it runs, the running server is that program, and this step replaces
its file.

    DIR="$HOME/.local/share/html-mcp-web"
    git clone https://github.com/MiiKiyoshi/html-mcp-web.git "$DIR"   # update: git -C "$DIR" pull --ff-only
    python3 -m venv "$DIR/.venv"
    "$DIR/.venv/bin/python" -m pip install -q -U pip                    # editable installs need a recent pip
    "$DIR/.venv/bin/python" -m pip install -e "${DIR}[mcp]"
    "$DIR/.venv/bin/html-mcp-web" mcp --check                          # lists the tools
    "$DIR/.venv/bin/html-mcp-web" editors fetch                        # with Node: the editors, once per release

After an update that pins newer editors, the page's server downloads them itself as it starts, where
earlier ones are installed and `update_check` is not `false`. Otherwise run `editors fetch` again.

The `[mcp]` extra brings python-pptx, which writes the PPTX export, python-docx, which
writes the DOCX export, and python-hwpx, which writes the HWPX export, reads the received
files a document is imported from and writes their exports back.

Chrome, when the user chose to install it:

- macOS: `brew install --cask google-chrome`, into `/Applications/Google Chrome.app`.
- Debian or Ubuntu: Google's package, since Ubuntu's own Chromium is a snap, which containers
  and some systems cannot run. As root, or with sudo before the second command:

      curl -fsSLO https://dl.google.com/linux/direct/google-chrome-stable_current_amd64.deb
      apt-get install -y ./google-chrome-stable_current_amd64.deb && rm google-chrome-stable_current_amd64.deb

- Elsewhere: the system's own Chromium package.

Then `google-chrome --version` confirms it, and on macOS
`"/Applications/Google Chrome.app/Contents/MacOS/Google Chrome" --version`.

## 4. Register

Remove a registration the user agreed to replace (`claude mcp remove --scope user html-mcp`,
`codex mcp remove html-mcp`), then:

    BIN="$DIR/.venv/bin"
    P="$BIN:<browser directory, if any>:/usr/bin:/bin"
    claude mcp add --scope user html-mcp -e PATH="$P" -- "$BIN/python" -m html_mcp_web.cli mcp
    codex mcp add html-mcp --env PATH="$P" -- "$BIN/python" -m html_mcp_web.cli mcp

The server is registered as a Python module, not as the `html-mcp` program in the same
folder, so that an update can replace that program's file while the server runs.

On Windows, join the PATH entries with `;` and use Windows folders: the directories above,
then `C:\Windows\System32` and `C:\Windows`, and the folder of `git`, which the review page's
update runs.

For Claude Code, also install the plugin from the checkout. It refuses html-mcp's tools other
than `guide()` and `setup_info()` until that context has read the files `guide()` lists, again
after each compaction. It refuses an edit of an artifact's main or content file in the same way,
until `guide()` has answered for that artifact and the files it lists are read. Its monitor
makes a session started in the folder listen for Call agent from its start to its end, unless
another session listens to that folder already, so a press reaches the agent with no request
to listen, however long the review page sits idle. It loads from the checkout in place, so an
update of the checkout updates it.

    claude plugin marketplace add "$DIR"
    claude plugin install html-mcp@html-mcp-web

## 5. Tell the user

Tell the user in their language what is included and how to start. Keep it to the following
information:

- `neutral-slides`: plain 16:9 slides without organization marks. The default template for slides.
- `neutral-report`: a two-column paper on A4. The default template for reports.
- `neutral-document`: a Word-style document, one column on A4. The default template for documents.
- `neutral-slides`, `neutral-report` and `neutral-document` guidelines: writing rules the agent
  follows for slides, for a paper and for a document. Selected by default for each layout.

They can add their own templates and guidelines, which will also appear among the choices at
setup.

Ask them to restart the agent in the folder where they want to work, then say "do html init"
once per folder. At setup, they just choose from the available templates and guidelines. They
can accept the slide defaults or name a change, such as a report or a document. After setup,
say "do html listen" to start reviewing. The agent gives them the review page address and gets
ready to handle their comments when they press **Call agent**. They open that address in their browser.
With the plugin, Claude Code started in a folder already set up listens on its own.
