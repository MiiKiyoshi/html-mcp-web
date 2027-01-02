<img src="docs/logo.png" alt="" width="96">

# html-mcp-web

Review an AI agent's HTML document, slides or paper from the rendered page, on a desktop, tablet, or phone, while Claude Code or Codex edits the source. Hand the finished slides over as an editable PowerPoint deck and a finished document as an editable Word or Hancom Hangul (한/글) file.

> ⭐ **If this helps your reviews, please give it a star.** It helps others find the project.

**[Slides example](examples/neutral-slides/)**

![A phrase highlighted on a rendered slide, the reviewer's question, and the agent's proposed rewrite of the sentence with Apply suggestion.](docs/hero.png)

**[Document example](examples/neutral-document/)**

**[Paper example](examples/neutral-report/)**

![A sentence highlighted on a rendered paper page, and the reviewer's question with the agent's answer beside it.](docs/report.png)

## What keeps the agent on track

- **It reads the rules, and reads them again.** In Claude Code, html-mcp's tools, and edits
  to an artifact's own files, stay locked until the agent has read the template's rules and the
  writing guideline in full, and they lock again after every compaction. A long session keeps
  working from the rules, not from a fading memory of them.
- **It fixes its own layout.** The way a programmer works through compiler errors, the agent
  checks each page it changes, gets a plain list of layout faults such as text spilling out of
  its box or a last line left nearly empty, fixes them, and checks again before you look.

## Install

Paste this into Claude Code or Codex:

```
Install html-mcp-web by following https://raw.githubusercontent.com/MiiKiyoshi/html-mcp-web/main/INSTALL.md
```

The agent checks for Python and Chrome, or Edge on Windows, shows you what it will install,
and installs once you agree. Start the agent again afterwards.

## Init

Once per folder, start the agent in the folder that holds (or will hold) your artifact and say:

```
do html init
```

The agent asks one question, what you are making, and shows the defaults for the rest in the
same message:

- **Document**: A4, one column, exports Word, Hangul and PDF. For a report (보고서), a proposal,
  a memo or a letter.
- **Slides**: 16:9, exports PowerPoint.
- **Paper**: A4, two columns like a journal or conference article, exports PDF. Only for a paper
  (논문).

The kind sets the template and the guideline: `neutral-document`, `neutral-slides` or
`neutral-report` (the paper's), plain and without organization marks, each with the writing rules
the agent follows for that kind. The defaults for the rest are a name taken from your request,
the `artifacts/` folder, where each artifact gets a folder named after it, and the first free
port from 8765. The agent asks about a page token and sharing only when other people log in to
the machine. Accept the defaults or name what to change. A new document or paper opens on a
starter page whose placeholders say what goes in each part, so you see the kind you picked
before the agent writes anything. To change the kind later, ask the agent: the layout and the
template change together, and the agent rewrites the content in the new kind's format.

## Listen

With the plugin installed, a recent Claude Code, one that runs plugin monitors, needs no
command: a session started in the folder listens for **Call agent** for as long as it runs,
however long the page sits idle. Open `http://localhost:<port>` in your browser, with the
`port` in `.html-mcp-web.yaml`. With the page token on, open the link `html-mcp-web link` prints
in the project folder instead, once in each browser; the plain address works there after that.
In Codex, or in a Claude Code without plugin monitors, say:

```
do html listen
```

The agent gives you the review page address, such as `http://localhost:8765`, and gets ready
to handle your comments when you press **Call agent**. Open that address in your browser. Say
`do html listen` again after the agent restarts.

Presses go to one session per folder. A Claude Code session that starts while another listens
leaves the presses to it, and `do html listen` in any session moves them there.

### Calling a second agent

To have a second agent answer in the same folder, name it under `agents` in
`.html-mcp-web.yaml`:

```yaml
agents:
  gemini:
    clients: [gemini, antigravity]
    efforts: [low, medium, high]
```

A choice then appears beside the bell: **Agent**, the session that is listening, and each
agent you named. The bell is green when the agent you chose is waiting, and a press reaches
that agent alone. A client whose name contains one of `clients` waits as that agent when it
is asked to listen. `clients` defaults to the agent's own name. `models` and `efforts` are
optional lists. When an agent has them, you choose one of each beside the bell, and the agent
is told your choice with the press, to pass on to the work it starts.

Such an agent waits with a command that ends after one press, for a client whose shell runs
a command to its end, and starts it again after it has answered.

## Reviewing

- Select text on the rendered page and press the **Comment** button beside it. **Add a note
  on the whole artifact…** in the ⋯ menu comments on the artifact as a whole.
- **Source** beside **Comment** selects the same words in the source editor, a formula by
  the TeX KaTeX keeps for it. The other way, **→ Preview** beside **+ Comment** in the
  editor's bar marks the selected source words on the page. Either turns the view to Split.
- The box tool, beside the search button over the artifact, turns a drag on a page into a
  box to comment on what has no text to select, such as part of a figure. The agent reads
  the box in page pixels and can look at just that part.
- Press **Call agent** when your comments are ready. The agent edits the source and replies
  in the same thread.
- **Resolve** a thread whose edit satisfies you, or **Reply** in it when it does not.
  **Archive** sets a thread aside, and it still takes replies. A line above the list says
  what was done, and its **Undo** puts it back.
- The number on the Comments tab counts the threads the agent answered last, and the
  **unanswered** view lists them.
- The search box above the list finds comments in any status by their words, `from:agent`
  or `from:me`, a source file as `file:`, and a day as `after:11-12` or `before:11-14`.
- The comments go by keys as a notebook's cells do. `j` and `k` move through them, Space
  opens one and shows its place, and `r`, `R` and `A` reply, resolve and archive. `?`, or
  **Help (?)** in the ⋯ menu, opens Help, whose **Keys** page lists every key. In the slide
  show the keys move the slides.

## Editing slides and documents yourself

Slides and documents have **Edit** and **Read** in the bar above the page. An artifact the agent made
opens in Read, the page as the agent wrote it, and nothing about it changes until you press Edit.
The first Edit, which only the project's owner can press, asks once: from then on you and the agent
edit a PowerPoint file, or for a document the Word or Hangul file you pick there, made from the page.
Making it takes as long as an export. A paper, whose two columns none of the three formats holds, has
no Edit.

- The artifact keeps its name, its kind, its guideline and its comments. A comment whose words the
  file's page does not show stays in the list with what it quotes.
- It goes on opening in Read until you choose Edit in that browser. Read never writes to the file.
- After the first Edit, Read shows pages made from the file. Its words may be set in other typefaces than on the HTML
  page, and in a document a page may end elsewhere.
- The HTML stays where it was and is no longer followed. **Versions…** in the ⋯ menu can go back to
  it. The file and its versions are kept, and the next Edit offers to open that file again or to make a
  new version of it from the page. What was edited in the file does not go into the HTML.
- A file whose versions or folder were damaged is mended when that is certain. One that cannot be opened is
  said to be so, and the next Edit moves what is left of it to a folder beside it, such as
  `file-pptx-kept-1`, and says where.
- The M in a deck's page numbers "N / M" follows when slides are added, copied or deleted. The
  editor itself shows the new M when it next opens the file.

The rest works as for a file you received, which the next section describes.

## Received Word, Hangul and PowerPoint files

An imported `.docx`, `.hwpx` or `.pptx` opens on the page in an editor for its format, and the
file itself is what you and the agent edit. A change is written into the file's own XML and every other byte is
kept. The received file stays beside it as it came. This needs Node 20.16 or newer and the
editors, fetched once with `html-mcp-web editors fetch` (about 76 MB, checked against a pinned
sha256, offline after). When an update needs newer ones, the page's server downloads them as it
starts, unless `update_check` is `false`. Without them the page shows the file read only and says why.

A Word or PowerPoint file can open in ONLYOFFICE instead. Its editors are no part of this package: put a
bundle of them made for it, and a folder of fonts, in place with
`html-mcp-web editors office <bundle> [<fonts>]` and restart the server. A change it makes that cannot
be written into the file as received is refused, and a file it cannot open or show whole opens in the
other editor, which the page says.

- **Edit** is the file in its editor and **Read** the pages made from it. On a tablet or phone the
  file opens in Read, and the editor loads when you tap Edit.
- What you type is saved about 1.5 seconds after you stop, or 5 in a file over 10 MB,
  every 12 seconds or so while you type on, on Ctrl+S, and when you leave the page. The bar says Saved, Saving or Not saved.
- **Comment** appears for words selected in Edit as it does in Read, and the comment shows in both.
  Pressing a comment in the list shows its words in the editor.
- When the agent edits the file, what you typed is saved first and the editor opens the new file
  at the place you were reading. A bar under it says what changed, and its **Undo** takes that
  edit back.
- **Changes** in the bar opens the file's tracked changes and comments in the sidebar. **Accept** or
  **Reject** decides a change, or all of them, and **Undo** takes a decision back. A change that only
  Word or Hangul can decide says so. **Reply** answers a comment in the file under your name, and in
  a Word file **Resolve** closes it.
- Struck-out words are not shown in the editor, so decide a paragraph's changes before you type in
  it. In a Word file, typing across struck-out words removes them. In a Hangul file, what you type
  in such a paragraph is not saved.
- Ask the agent for suggestions and it proposes changes for you to decide in the same list. A Word
  file holds them as tracked changes at once. For a Hangul file they wait beside it until you accept
  them, and one whose surroundings have changed since can only be rejected.
- **Download a copy for sending…** in the ⋯ menu puts your open comments on the page into a copy of
  the file, and for Hangul the agent's open proposals as tracked changes. What the agent and others
  wrote is left out unless you tick it. Afterwards the page lists what could not go in.
- **Versions…** in the ⋯ menu lists every version kept. **Restore** makes an old one the file as it
  is now, and that is a version too. The versions of a file take 500 MB at most, which a deck of 29 MB
  fills with about 17, and Versions says so.
- In a PowerPoint file **File comments** in the bar lists its comments to be read. PowerPoint
  tracks no changes, so the agent edits the slides directly, and there is no copy for sending. A chart or SmartArt drawing
  pasted into a deck cannot be written yet: nothing is saved until you undo the paste.
- A picture you put into a PowerPoint or Hangul file has to be a PNG, JPEG or GIF of 32 MB at most.
  The editor takes any other out again and says so.
- "Not saved" with a reason means that a change could not be written without risk to the rest of the
  file, such as one to a drawing. Nothing was written. **Undo last change** takes it back, and
  **Reload file** opens the file without it. Until a later save holds the change, Versions lists a
  copy of the file with it, also after the page is closed.
- "Not in the file" means that the change is kept as a version, but the file in the artifact's folder
  could not be written, as when Word on Windows holds it open. It is written once that is possible.
- When someone changed the same paragraph meanwhile (in a deck, the same slide), or put another file in its place, your version
  is kept as a copy. The page offers it for download until you take or dismiss it, and Versions
  lists it.

A document imported before this version is still edited as HTML. **Edit as file** in its ⋯ menu,
shown to the project's owner, writes the edits made so far into the file and edits the file
from then on. There is no way back.

## Suggested edits

The thread shows the source the agent would change as a −/+ pair, and the Source view marks
the same text in red. **Apply suggestion** writes the change into the file, and **Reject** turns it
down, which the thread records. Proposing again replaces the proposal.

For a deck edited as a file the suggestion is a set of operations on it: the thread shows the texts they
change, or a line for one that changes none, and **Apply suggestion** is one step of Undo. It is refused
where what it changes was changed since. In a Word or Hangul file the agent proposes the change in the file. A suggestion on the HTML made before the first Edit stays in its thread, and can be
applied after going back to the page.

## Editor keys

The Vim button in the editor's bar turns on Vim keys, and the page remembers the choice.

- `:w` saves. `jj` typed quickly, Escape or Ctrl+[ leaves Insert mode.
- `gc` comments on the text a motion or a visual selection covers, and `gs` marks that text
  on the page.
- `K` opens the comment under the cursor in the comment list, and `K` there comes back.
- A yank also goes to the system clipboard.

With or without Vim keys, Ctrl+S saves, Ctrl+Alt+M comments on the selection, Ctrl+Alt+P
marks it on the page, and Ctrl+Alt+K opens the comment under the cursor. Ctrl+Alt+Enter
presses Call agent. On macOS, Cmd takes the place of Ctrl and Option of Alt in these.
Ctrl+[ drops a comment being written, with Ctrl on macOS too.

Settings can hold the cursor's line a third or half of the way down the editor, so the
text moves under it as the keys move the cursor.

A browser extension that drives pages with Vim keys takes Escape and Ctrl+[ before the
editor does and moves the focus out of it, which leaves the editor in Insert mode. Turn the
extension off for the review page's address.

## Files

The folder button at the left of the top bar opens the project's files as a tree. It lists the
folders, the pictures and PDFs, and the files whose names match the `watch` patterns, by default
the artifacts' pages, styles and scripts. Names that start with a dot, such as
`.html-mcp-web.yaml`, are not listed, and the panel does not read or change them.

Click a file to open it. An artifact's files open with the artifact, its source in the Source
and the page a template built from it in the Preview. A picture or a PDF shows over the page,
and any other file downloads.

A row's ⋯, or a right click, renames, downloads or deletes it, and the ⋯ at the top makes a
file or a folder or uploads files. Drop files or folders from your computer onto a folder to
upload them there, and drag a row onto a folder to move it. A deleted file goes to
`.html-mcp-web/trash` in the project and stays there for seven days. An artifact's `main` and
`content` files, and the folders that hold them, keep their names and places, since
`.html-mcp-web.yaml` names them there.

In the tree, the up and down arrows move from row to row, the right arrow opens a folder and the
left arrow closes it. Enter opens a file, F2 renames it, Delete deletes it, and Shift+F10 opens
its menu. On a wide screen, drag the panel's right edge to widen it, or the divider beside it
once the panes are arranged in [Layout](#layout).

## Layout

On a wide screen in landscape, **Layout** in Settings, the gear button in the top bar, draws the
page's panes as boxes: Files, Preview, Source and Comments. Drag a box to a column's edge to give
it a column of its own, or onto another box to stack the two, and the page lays its panes out the
same way. Drag the dividers between the panes to resize them. **Reset** brings back the usual
layout, and the browser keeps the arrangement.

## Export to PowerPoint, Word, Hangul, PDF and PNG

**Export PPTX** in the ⋯ menu makes an editable PowerPoint deck of the slides, **Export DOCX**
and **Export HWPX**, shown for a document, make an editable Word file and an editable Hangul file
of it, and **Export PDF** prints every page. The PowerPoint deck has a slide layout for each kind of page
it uses (cover, contents, divider, body, closing), so a slide you add to it has the deck's ground, title
bar, logos and footer. [`templates/KITS.md`](templates/KITS.md) 12.4 and 12.5
say what each part of a document becomes in Word and in Hangul.

**Import DOCX, HWPX, HWP or PPTX** in the same menu, shown to the project's owner, makes an artifact of
a received Word, Hangul or PowerPoint file, and Export DOCX, HWPX or PPTX writes it back in its own format,
changing only what was edited. An `.hwp` is converted to `.hwpx`, which may lose parts, so the
page names what it loses and imports it only once the owner accepts, and it comes back as
`.hwpx`. Export PDF prints an imported document on A4 sheets, whatever its page size. From a
shell, in the project's folder, or in a new folder where it makes the project:

```
html-mcp-web import ~/Downloads/application.hwpx --name application
```

`--name` names the artifact, the file's name without its extension by default, `--folder`
sets its folder, `artifacts/<name>` by default, `--accept-loss` imports an `.hwp` once the
losses the command printed are read, and `--port` sets the port of a project the command
makes, 8765 by default. [`templates/KITS.md`](templates/KITS.md) 12.6 and 12.7 say how the
agent edits an imported document and what its export writes.

A file imported now is edited in place, as [Received Word, Hangul and PowerPoint files](#received-word-hangul-and-powerpoint-files)
says, and its Export button hands it over as it is.

From a shell, `html-mcp-web render` prints a project's artifacts the way Export PDF does and
saves each page as `p1.png`, `p2.png` and on:

```
html-mcp-web render ~/talks/autumn --artifact talk --out pages
```

Without `--artifact` it prints every artifact, each into a folder of its own named by its
alias. `--dpi` sets the resolution, 96 by default, and `--gray` saves the pages in gray. The
command prints through a server of its own and leaves the project as it was, so it can print
a project whose review page is open in another session.

## On a tablet or phone

![The review page on a tablet and a phone: the commented phrase on its slide above, its thread below.](docs/mobile.png)

Use the port number in the review page address, the `port` in `.html-mcp-web.yaml`. Forward
that port over SSH from Termux on Android or iSH on iOS, then open the same address in the
phone's browser.

```
ssh -L <port>:localhost:<port> <server>
```

With the page token on, open the link `html-mcp-web link` prints on the server instead, once.

While you write a comment, its box stands just above the keyboard.

On a phone the artifact tabs give way to one button naming the artifact shown, which lists
them all, and **Fit column** over a document or a paper zooms to one column of text; pressed
again, it goes to the next column. **Fit** gives the whole page back.

## Inside another page

The page can run in another page's frame, as in labdeck, where labdeck's tabs are the projects
and the page's own tabs the artifacts of one. It takes the frame for labdeck's when the frame
is named `labdeck-dark` or `labdeck-light`, and for any host when the address carries
`?embedded=1`. In a window 900 px wide or wider, where labdeck shows tabs of its own, the
artifact tabs become a second, quieter row of small tabs, the status keeps its dot without
its word, and Settings moves into the ⋯ menu. Narrower, the page keeps its usual bar.

Once you switch artifacts, or when the address already names one, the address keeps
`?artifact=<alias>` for the artifact shown. In a frame the page also tells its host each artifact
it shows, on load and on every switch, with this message. It is posted to the host's own origin
only (taken from `location.ancestorOrigins`, or else from the referrer), and only when that host
is on this machine: `localhost`, a name under `.localhost`, `127.0.0.1` or `[::1]`. Any website can
frame the page's port, so another host is told nothing unless `frame_hosts` in the config names
its origin, as a tunnel's `https` address does for labdeck seen from another machine:

```js
{ type: "html-mcp-artifact", alias: "talk", kind: "slides" }   // kind: document, slides or paper
```

## Working with others on this machine

On a Linux server that several people log in to, you can let chosen accounts open your review
page. In Settings, **Share** lists the accounts on the machine that have a home folder, marks
those logged in now and those that run labdeck or a review tool, and shares the page with each
account you tick. The choice is saved as `share` in `.html-mcp-web.yaml` and applies at once.
Once `share` is set, the page answers only you and those accounts, and refuses any other
account even when it knows the port. Untick an account and its open page is closed.

The page knows each person by their account on the machine, so nobody signs in. Each comment
and reply names the account that wrote it, `from:me` finds your own, and only the writer of a
message can edit or delete it. A teammate can comment, reply, edit the source, apply or reject
a suggestion, use the files panel, and press **Call agent**. The press wakes your agent, whose
line says which teammate pressed, so one agent keeps the context of the whole review. **Update**
and **Share** stay yours, and a teammate's Settings says whose page it is instead.

Share only with people you would let work in your account: a teammate who saves the source
works in your files as you. Your agent follows their requests, limited to the project.

## Configuration

Edit `.html-mcp-web.yaml` in the project folder. A saved change applies at once, except
`port`, which applies when Claude Code or Codex restarts.

```yaml
artifacts:
  talk:
    layout: slides
    main: artifacts/talk/slides.html
watch:
- '*.html'
- '*.css'
- '*.js'
- '*.svg'
- '*.png'
- '*.jpg'
- '*.jpeg'
- '*.gif'
- '*.webp'
ignore: []
port: 8765
```

Ask your agent for another deck, document or paper in the same project, or add one yourself. It
starts from a starter file in `artifacts/<name>/`:

```bash
html-mcp-web add --name notes --layout document --template neutral-document
```

| Field | Effect |
|---|---|
| `artifacts.<alias>` | The artifact's one name. The review page shows it on the artifact's tab, the agent's tools take it or the path of the artifact's `main` or `content` file, and the artifact's comments are kept in `.html-mcp-web/comments/<alias>.json`, a slash in the alias written `%2F`. Any name without a space at either end. |
| `artifacts.<alias>.layout` | `document` (A4, one column, exports Word, Hangul and PDF), `slides` (16:9, exports PowerPoint) or `report`, a paper (A4, two columns like a journal, exports PDF). The layout and the template are one choice: `html-mcp-web config` refuses a template of another layout, and sets both in one command, `html-mcp-web config artifacts.<alias>.layout document artifacts.<alias>.template neutral-document`. |
| `artifacts.<alias>.main` | The HTML file the page shows. Each artifact keeps its `main` and `content` in a folder of its own, and two artifacts with either file in one folder stop the configuration with an error naming both. |
| `artifacts.<alias>.file` | The file the artifact is edited in since its first Edit, in a folder beside `main` or `content`, which then name the page it was made from. The review page writes this line and takes it out; removing it by hand shows that page again. |
| `artifacts.<alias>.template`, `.content` | A template name and the content file it builds `main` from. |
| `frame_hosts` | Origins besides this machine's own (`localhost`, `*.localhost`, `127.0.0.1`, `[::1]`) whose pages may frame the review page and be told which artifact it shows, as `[https://tool.example.org]`. None by default. |
| `guideline` | A writing guideline the agent follows, such as the built-in `neutral-slides`, `neutral-report`, or `neutral-document` (which extends `neutral-report`). A guideline built on the neutral guideline of one layout applies to that layout's artifacts, and an artifact of any other layout follows that layout's own neutral guideline. |
| `watch` | Files whose saves refresh the page. The file panel lists them, and pictures and PDFs. |
| `ignore` | Patterns excluded even when they match `watch`. |
| `port` | This folder's review page port. Any free port works. Init picks the first free one from 8765, so each folder can have its own. |
| `agents` | Agents the bell can call beside the session that is listening. See [Calling a second agent](#calling-a-second-agent). |
| `banned_words` | `true` unless set to `false`: `layout()` reports the words the guideline bans. See [Words your guideline bans](#words-your-guideline-bans). |
| `update_check` | `true` unless set to `false`: the page asks once a day whether GitHub has commits this install lacks, which the ⋯ menu then offers as **Update**. |
| `share` | Account names on this machine, such as `[kim, lee]`, that may open the page beside you. Once set, even as `[]`, the page answers only you and those accounts, and the page token is not used. Linux only. **Share** in Settings writes it. See [Working with others on this machine](#working-with-others-on-this-machine). |
| `page_token` | `true` makes the page answer only a browser that opened its link, which `html-mcp-web link` prints with a token kept in `~/.config/html-mcp-web/page-token` for your account alone, and the agent's tools, which read the token there. It is for a machine other people log in to, where any account can reach the page's port. A browser keeps the token after the first visit, so the plain address goes on opening the page there and serves as a bookmark. Unset means anyone on this machine can open the page. |

## Updating

When GitHub has commits your install lacks, the ⋯ menu at the top of the page shows
**Update (N new commits)** above the running version. Click it to pull them and install them.
html-mcp then starts the new code by itself between your agent's calls, once no layout check
is under way, without losing its connection to the agent, and a band across the page asks you
to reload it. Claude Code sees
the new code's tools at once; the instructions html-mcp gave the agent when it connected
change only when it connects again. An html-mcp started by older code keeps running the code
it started with, so the band then asks you first to reconnect it in your agent: in Claude Code
with `/mcp`, and in any agent by starting it again.

An install that was not made with the steps in [INSTALL.md](INSTALL.md) cannot update itself,
and the page tells you to ask your agent to update html-mcp-web.

## Your own templates and guidelines

Put a template in `~/.config/html-mcp-web/templates/<name>/`. Start from a copy of
`templates/neutral-slides`, as [`templates/SKINS.md`](templates/SKINS.md) explains. Put a
writing guideline for the agent in `~/.config/html-mcp-web/guidelines/<name>/GUIDELINE.md`.
To build on a built-in guideline, [`neutral-slides`](guidelines/neutral-slides/GUIDELINE.md),
[`neutral-report`](guidelines/neutral-report/GUIDELINE.md), or
[`neutral-document`](guidelines/neutral-document/GUIDELINE.md), instead of copying it, open your
file with this front matter, write only the rules you add or change, and say that yours win
where the two differ:

```markdown
---
extends: neutral-slides
---
```

Other keys in the front matter are left alone, so `GUIDELINE.md` can be a link to a Claude
skill's `SKILL.md`, which opens with the skill's `name` and `description`.

A name you use replaces the built-in one of the same name. `do html init` offers both.

### Words your guideline bans

Put the words you do not want on a page in `banned-words.yaml`, beside your `GUIDELINE.md`:

```yaml
words:
  - pattern: 부풀(린|려)
    use: 발효
  - pattern: \bvery\b
```

`pattern` is a JavaScript regular expression, matched without regard to case, so one entry can
take every ending of a Korean verb. `use` is what to write instead and may be left out. Where a
page shows such a word, `layout()` and the sidebar's **Problems** tab give an error with the
page, the word, the text around it and the words to use, and the agent rewrites the line.

- The speaker scripts are checked only with `scripts: true` on a line of its own in the file.
- Code, math and hidden text are not checked. To keep a word in one place, such as a quotation,
  put `data-allow-banned` on its element: `<p data-allow-banned>…</p>`.
- A guideline without the file bans nothing, and no built-in guideline has one. A guideline that
  extends yours takes your list along with your rules.
- `html-mcp-web config banned_words false` turns the check off for a project, and `true` turns it
  on again.

## See also

[tex-mcp-web](https://github.com/MiiKiyoshi/tex-mcp-web) reviews a LaTeX paper from its PDF the same way, while the agent edits the source.

## Acknowledgements

MIT licensed. See [`LICENSE`](LICENSE). The source editor uses [Ace](https://ace.c9.io/) under the BSD license, and its license is included with the bundled files. Full-screen wheel navigation adapts the intent-detection strategy from [Swiper's Mousewheel module](https://github.com/nolimits4web/swiper/tree/master/src/modules/mousewheel) by Vladimir Kharlampidi and the Swiper contributors, under the MIT license.

The page images that the agent looks at are rendered with [PyMuPDF](https://github.com/pymupdf/PyMuPDF), which is installed as a separate package and is licensed under the GNU AGPL 3.0 or a commercial license from Artifex.
