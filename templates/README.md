# Authoring a paged HTML document

Edit the file named by `edit_file` in `guide()`'s answer.

## Reading the documents

In each new or resumed context, and after a reset or compaction, call `guide()` and read every file in its `read` list in full before editing.

Consult references in `consult`, including [KITS.md](KITS.md), only by the article needed for the current component or layout report. Read [SKINS.md](SKINS.md) when developing a skin. [REVIEWER.md](REVIEWER.md) is the text you copy verbatim to the independent reviewer under [PRODUCTION.md](PRODUCTION.md) Article 4.

## With a template

`init --template <name> --content artifacts/talk/content.html --main artifacts/talk/slides.html` creates missing source files and builds the output. Edit the content file. The template rebuilds the main file on save. Build failures appear as `build_error` in `layout()`.

```html
<!doctype html>
<meta charset="utf-8">
<title>Document title</title>
<body data-author="Author" data-meta="Affiliation|Second line">
<aside class="script"><p>Cover script.</p></aside>
<section data-title="Page title">
  <!-- Optional lead. Follow the configured guideline for its use and wording. -->
  <p class="lead">Page introduction.</p>
  <!-- Figure, table, or other content. -->
  <!-- Optional takeaway. Follow the configured guideline for its use and wording. -->
  <p class="takeaway">The answer supported by the content.</p>
  <aside class="script"><p>Script for this page.</p></aside>
</section>
</body>
```

A deck makes a cover and then one page per section, and a report sets the sections as a two-column paper whose text runs on across columns and pages. A document sets blocks in the order the content gives them, in one column on A4, and exports to Word and Hangul. [neutral-document/README.md](neutral-document/README.md) describes its content file, and KITS Article 12 says what it becomes. A document can also come from a received Word or Hangul file, through `html-mcp-web import` or Import in the ⋯ menu; it then exports back to that file's format only, and KITS 12.6 and 12.7 say how its content is edited. [KITS.md](KITS.md) gives what every part of this file becomes, and in Articles 9 and 10 what only a deck or only a report has, such as the takeaway and the speaker script of a deck.

Image paths are relative to the project directory containing `.html-mcp-web.yaml`, not the content file.

## Without a template

`init` creates a minimal document at `--main` if the file does not exist. Its body contains only `main.pages`, whose page children are `section.page`. The viewer, layout checker, and exporter use that structure. `--layout slides` makes each page a 1280 × 720 CSS pixel slide, and `--layout report` or `--layout document` an A4 page (210 × 297 mm).
