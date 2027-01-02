# Artifact Kits

Artifact Kits are what every artifact is built from, whatever its template, skin or layout. These articles say how content uses them. Consult the article needed for the current figure or page, and read [PRODUCTION.md](PRODUCTION.md) in full for production rules.

## Article 1. Principles

1.1 **Each feature has one shared markup.** One feature has one markup. A feature in Articles 2 to 8 is written the same way in a deck, under any skin, and in a report, and every template takes it from the same code.

1.2 **Every output carries the same content.** One feature has one result on every output. What the browser shows, the printed PDF and the PowerPoint export carry the same text, marks, numbers and figures. Article 8 names what an export turns into another form.

1.3 **Content names a role, never a look.** Content names a role, never a look. A highlight, a table, a citation or a formula is marked by what it is, and the skin and the layout decide its colour, size and face. A style attribute does not restate what a component already sets. Only `data-tables` (4.7) chooses a look, for every table of the document at once. An imported document's runs and paragraphs carry the received file's look as data, which its export writes back (12.6).

1.4 **A layout adds only its document's features.** A layout adds only what its kind of document has. Article 9 lists what only a deck has, Article 10 what only a report has and Article 12 what only a document has, and the look each gives the shared features. A component of Article 9 is not drawn in a report.

## Article 2. The content file

2.1 **Body attributes carry author and meta lines.** `<title>` is the document's title. `<body>` carries `data-author`, the author line, and `data-meta`, further lines separated by `|`. Optional `data-sub` adds a subtitle, and optional `data-tables` sets how the document's tables are drawn (4.7). A document needs neither (12.2).

2.2 **data-lang declares the content language.** `data-lang` on `<body>` names the language the content is written in, `en` when it is absent. A document declared `ko` breaks Korean lines only between words, in every layout, and sets Hangul in Noto Serif CJK KR and Noto Sans CJK KR, which the builder subsets to the characters the document uses and embeds, so the layout check, the PDF and every reader break the same lines. In a document declared `ko`, `ja` or `zh`, the builder marks each run of Latin letters outside math and code as English, so a layout that hyphenates breaks those words by English rules. A justified line of a `ko` document spreads its slack between Korean letters as well as between words, and inside those English words only between words. In such a document a line may also end before an opening parenthesis written against a word of two letters or more, as in `SGS-LoRA(Self-Gated`.

2.3 **Each body section is one titled part.** Each direct `<section>` of `<body>` is one part of the document with its name in `data-title`. Article 9 says what a part is in a deck and Article 10 in a report. A document has no sections (12.2).

2.4 **Top-level ol.references defines the references.** `<ol class="references">` directly in `<body>`, outside all sections, defines the references under Article 7.

## Article 3. Text

3.1 **p carries prose, p.note a note.** `p` carries prose. `p.note` carries one explanatory note and `ul.notes` several, one per `li`. `p.lead` is an optional introduction whose inclusion and wording the configured content guideline governs. In a deck, `p.footnote` carries a note on marked words, set apart from them (9.15).

3.2 **pos and neg mark improvement and regression.** `pos` and `neg` mark an improvement and a regression. `nw` keeps a short label or status on one line.

3.3 **Identifiers use code, multiline excerpts use pre.** `code` carries identifiers. `pre` carries a code or file excerpt over several lines and keeps its line breaks. Both are set in Deck Mono, a subset of Noto Sans Mono that the builder embeds whenever either or a `monospace` family (3.6) occurs, so the layout check and every reader use the same code face. How each is drawn is the layout's, under 9.12 and 10.7.

3.4 **mark data-hl colours a span by role.** `<mark data-hl="N">` colours a span by its role, with `N` from 1 to 5. A `<mark>` without `data-hl` takes role 1. It works in prose, table cells, lists, `code`, `pre`, and the HTML of an SVG `<foreignObject>`. The roles are light tints and the text keeps its own colour. The skin sets `--hl-1` to `--hl-5`, so content marks a role and never writes a colour. The browser fits the colour to the letters, so a figure needs no rectangles sized to its text. Fields in the lines of a file shown in a figure are marked in a `pre` inside a `<foreignObject>`:

```html
<foreignObject x="20" y="40" width="400" height="60">
  <pre style="margin: 0"><mark data-hl="1">key</mark> item <mark data-hl="2">0.5</mark></pre>
</foreignObject>
```

3.5 **p.hl-legend names the highlight roles.** `p.hl-legend` names the roles with the same marks, each holding its role's name, as in `<p class="hl-legend"><mark data-hl="1">key</mark> <mark data-hl="2">value</mark></p>`. It also works inside a `<foreignObject>`.

3.6 **Generic families map to embedded faces.** The builder sets every `font-family`, in an attribute of an SVG element or in a `style`, in a face the layout embeds, chosen by the first generic family in the list: `monospace` in Deck Mono, and in a report `serif` and `sans-serif` in the report's text and heading faces, in a deck `sans-serif` in the deck's face. A list of named faces only, such as the mathtext of an SVG matplotlib saves with its text kept as text, takes the `sans-serif` face. So a figure label measures the same in the layout check and in every browser. A generic family the layout does not embed, such as `serif` in a deck, stops the build. A report sets its text without ligatures or contextual alternates: a PDF printed from it carries such a glyph under a wrong character, and the words it is in are copied and searched wrongly.

3.7 **A callout ties a sentence to a place in a figure by one number.** A callout is a whole number from 1 to 20 in a ring of the skin's `--callout` colour, its accent unless the skin sets another. In text it is `<span class="callout">N</span>`, in a `li`, a `p` or a table cell, as in `<li><span class="callout">2</span> Boil the water</li>`. In an SVG it is `<text class="callout" x="…" y="…">N</text>`, with `x` and `y` the middle of the ring; the builder draws the ring around it, 1.7 times the number's `font-size` across (14 by default), with its digits in the middle. The ring in text is 1.7 times its digits' type across, which is 0.82 of the text around it, and stands with its middle at the middle of the capitals beside it without moving the lines apart. The same number in both places names the same thing. A list item that opens with a callout is numbered by it: it draws no marker of its own, its lines after the first, wrapped or after a `br`, start under the words after the ring, and a list whose every item opens with one stands where the text around it starts. The item needs no style of its own for this. A callout holding anything else, or a figure's callout without `x` or `y`, stops the build. A ring in a figure is drawn in the figure's units, so it matches the text's ring only where the figure is drawn at its own size.

## Article 4. Tables and units

4.1 **Cells align left except in table.num.** Every cell of a `table` aligns left. `table.num` marks a table of numbers: its first column aligns left and the others right, and each cell aligns by the column it occupies under `rowspan` and `colspan`. A head cell spanning several columns is centred over them. `sep` on a cell draws a column boundary at its left.

4.2 **p.units carries a table's shared metrics.** `p.units` carries shared metrics, units, values shared by every row, brief metric definitions, and notation keys for a table or plot. Production clause 2.2 governs its placement and its consistency across pages.

4.3 **div.table-fit sizes a table to its contents.** `div.table-fit` sizes a compact table to its contents and centres it, as in `<div class="table-fit"><p class="units">…</p><table>…</table></div>`. The table's `p.units` goes inside the same wrapper, before the table, so it ends at the table's right edge, and a key longer than the table wraps to its width. A deck's tables are as wide as their contents without it (9.7).

4.4 **p.table-head names a slide table.** `p.table-head` carries a slide table's heading, set bold at the table's top left. It stands first, before the table's `p.units`, in one wrapper with the table, a `div.table-fit` or a plain `div`, so that the spreading of 9.5 moves heading and table as one block: `<div><p class="table-head">Load features</p><p class="units">…</p><table>…</table></div>`. A report table is named by its caption instead (10.4).

4.5 **Top th rows form the table head.** The rows of `th` cells at the top of a table are its head, written in a `thead` or not. Rows after it may be split into several `tbody` groups, such as a row of averages after the designs.

4.6 **Wide tables share width as tabularx does.** A table too wide for its place shares the width as LaTeX's tabularx does. A column whose longest line fits in an even share of the width left keeps that line whole, and the columns of longer text divide the rest and wrap.

4.7 **data-tables="plain" draws tables as a paper does.** `data-tables="plain"` on `<body>` draws every table of the document as a paper does, under any skin. The head cells, the rules under the head and over a `tfoot`, `p.table-head` and `p.units` take the text's colour, and no cell is bold but what the content marks with `<strong>` or `<b>`, so the words the page is about are the ones that stand out. `pos` and `neg` keep their colours at the text's weight. The rule under the head stays heavy and the rows keep their light lines, as booktabs draws them. It is a setting of the whole document, so all its tables are drawn one way and the content still names no colour (1.3). A report draws its tables this way already (10.9), so there it changes only the weight of `pos` and `neg`. Any other value stops the build.

## Article 5. Figures

5.1 **Inline svg carries figures at viewBox proportions.** Inline `<svg>` carries a figure with exact labels that stay sharp in print. The element takes the width it is given, and in a deck it stops at its `max-height`. The drawing keeps its `viewBox` proportions inside that box, so a differently shaped `viewBox` leaves unused bands. Production clause 2.3 governs the box and drawing size.

5.2 **Figure formulas go in foreignObject.** A formula or other HTML in a figure goes in a `<foreignObject>` placed and sized where it belongs, holding HTML such as `<div style="font-size: 18px">$…$</div>`, directly in the `<svg>` and not in a `<g>`. The `<svg>` needs a `viewBox` and the default `preserveAspectRatio`. A `<foreignObject>` can hold an equation followed by its HTML definition list within the same panel or column. The builder draws the HTML over the figure at that place and scale, in the middle of the `<foreignObject>` from top to bottom, and it renders like body text on screen and in print, with no margin around a display formula. Its lines step by 1.35 times their own font size, as a wrapped label's do (5.3), and its blocks stack without the page's paragraph space. A formula in an SVG `<text>` stops the build.

5.3 **One text element holds one complete label.** One `<text>` holds a complete label. `data-wrap="<width>"` gives its available width in `viewBox` units, and the document breaks it into lines when it opens, in the document's own face. Lines break at spaces and, inside a run of Latin letters, at an English hyphenation point with at least two letters before it and three after, where the line keeps a hyphen. A word in another script, such as a Korean word, is never broken. `x` and `y` start the first line. `data-align` is `left` (the default), `center` (`x` is the middle of every line), `justify` (spaces widen every line but the last to the full width) or `balance` (the same line count at the narrowest width, so the last line is no shorter than the rest). `data-line-height` gives the step between lines in font sizes, 1.35 by default. Text is plain, and a nested `tspan` contributes only its words. `data-max-lines="<n>"` sets the allowed line count.

5.4 **data-fit picks the largest fitting font size.** `data-fit="<width>x<height>"` gives a label a whole box instead, and `data-fit-range="<smallest> <largest>"` its font sizes, 8 to the document's own size by default. The largest size in half-pixel steps whose lines fit the height is chosen, and the smallest is drawn when none fits. `data-fit-stretch` sets when lines are reported loose, 2 by default: under `justify` a space may widen to that multiple of a natural space, otherwise a line may fall to the width divided by it. 1.5 suits a row of cards that must read evenly.

5.5 **Raster figures go in img.** `<img>` carries a raster figure. Production clause 2.4 governs `max-height`, proportions and readability. In a deck, a `figure` gives a picture its caption (9.16).

5.6 **data-center centres a label on its shape.** `data-center` on a `<text>` sets the middle of its letters at `x` and `y`, so a label set on a shape takes the shape's middle there, as in `<text x="150" y="120" data-center>+</text>` on `<circle cx="150" cy="120" r="10"/>`. The letters' extent is measured in the label's own face, italic overhang included, and the label is moved by `dx` and `dy`. Its `dominant-baseline` is replaced. `data-center="x"` centres across only and keeps the baseline at `y`, and `data-center="y"` centres down only and keeps `text-anchor`. A centred label is one line of plain text, and the build stops on one holding markup or with `data-wrap` or `data-fit`. On a `<foreignObject>`, `data-center` sets the middle of its HTML's letters, a fraction's rule and a root's sign included, at the middle of the `<foreignObject>`, with the same `"x"` and `"y"`. A report keeps the positions measured when its pages were set (10.13), and a deck measures them when it opens.

## Article 6. Math

6.1 **Dollar signs delimit inline and display math.** `$…$` is inline math and `$$…$$` display math. `\(…\)` and `\[…\]` also work. A literal dollar sign is `\$`, since two plain dollar signs on one line otherwise read as a formula.

6.2 **Embedded KaTeX renders math the same everywhere.** KaTeX renders the math, and its renderer and fonts are embedded, so the file is self-contained and prints as it displays. A document without math carries none of them. The same formula gives the same markup in every layout. Its size against the text is the layout's: a deck sets inline math at KaTeX's 1.21 times the text and a display formula at its paragraph's size, and a report sets both at the text's own size, as TeX does.

6.3 **Equation and definitions share one wrapper.** An equation with its definitions under production clause 2.8 keeps them in one wrapper:

```html
<div>
<p>$$A = \pi r^2$$</p>
<ul>
<li>$r$: circle radius · $A$: circle area</li>
</ul>
</div>
```

Short definitions may share an item, with the middle dot outside the math delimiters. In a report, write the equation as `<p class="eq">` inside the wrapper so it takes its number (10.5).

## Article 7. References and citations

7.1 **Citations name li ids in ol.references.** Each reference in `ol.references` is one `<li id="key">…</li>`. A citation is `<cite>key</cite>` or `<cite>key1, key2</cite>`, in text or in the `<text>` of an inline `<svg>`.

7.2 **References are numbered by first citation.** References are numbered in the order first cited across the document, and citations show bracketed numbers such as `[1]` or `[2, 1]`, kept on one line in a wrapped label. Uncited references are not listed. Where the list stands is the layout's, under Articles 9 and 10.

7.3 **Bad reference keys stop the build.** A missing or duplicate reference ID or an undefined citation key stops the build.

## Article 8. Outputs

8.1 **The PDF prints the browser's layout.** The printed PDF is the pages as the browser lays them out, with their backgrounds and highlights.

8.2 **PowerPoint export keeps slide content editable.** PowerPoint export makes each slide's text, tables and shapes editable at their places. A highlight becomes the run's highlight in its colour. A callout in text becomes the circled digit of its number in its colour, as wide as its ring, and one that opens a list item is followed by a tab to where the item's later lines start. A list item whose lines hang after a label or an arrow (9.17) is a paragraph for each place its lines start, and one that opens with a label writes its dot or number as its first letters and fills the room its label leaves with spaces. An SVG figure stays a vector and the HTML over it becomes a picture over the vector. A paragraph, list item or table that holds math becomes one picture of itself, so its text is not editable. Each kind of page the deck uses (cover, contents, divider, body, closing) is a slide layout of that name, holding the ground, title bar, logos and footer bar, so a slide added to the file has them; a body page's title is the slide's title placeholder and its page number the slide-number placeholder. A report is printed, not exported to PowerPoint.

8.3 **Word and Hangul export make a document editable.** Export DOCX makes an editable Word file of a document, as 12.4 says, and Export HWPX an editable file of Hancom Hangul (한/글), as 12.5 says. A deck and a report have neither.

## Article 9. Decks

9.1 **Only body pages get a title bar.** A section is a body page with a title bar unless `data-layout` is `contents` or `divider`, which omit the bar and fill the page, or `closing`, which is drawn as the cover (9.14). An `outline` page is a body page that lists the parts (9.13). Any other `data-layout` stops the build.

9.2 **Contents page lists parts as numbered items.** A contents page lists the parts:

```html
<section data-layout="contents" data-title="Contents">
  <ol>
    <li>Background
      <ul>
        <li>Context</li>
        <li>Question</li>
      </ul>
    </li>
    <li><span class="venue">Venue</span>Name of the work<span class="by">(authors)</span></li>
  </ol>
</section>
```

`data-title` draws the heading and the rule under it. Each outer `<li>` takes its number in list order, and a continuation page with `<ol start="3">` begins at 03. `span.venue` sets smaller text before the name and `span.by` after it. One `<ul>` at the end of an outer `<li>`, after its own text, defines subitems: unnumbered smaller lines under the item's text, each after a short solid bar in the text colour. Subitems do not affect the numbering.

A list with subitems and at least two outer items stays in one column while it fits and takes two when one overflows, measured in the skin's type. Items fill the left column, then the right, and an outer item does not split. `data-columns` from 1 to 9 sets the count: `1` keeps one column and `2` gives two even without subitems, with long items wrapping in their column. A skin picture behind a list in columns fades. `data-scale`, a positive number such as `0.8`, scales the whole list, numbers and subitems included, from its top left while the heading keeps its size, which leaves unused space on the right even with columns. Production clause 2.1 gives the order for adjusting columns and scale.

9.3 **A divider page opens a numbered part.** A divider opens a part:

```html
<section data-layout="divider" data-no="01">
  <p class="label">Section name</p>
  <img class="shot" src="figures/opening.png" alt="">
</section>
```

`data-no` is the part's number, set beside its name in `p.label`. An optional `img.shot` places a picture to the right.

9.4 **data-appendix starts separate appendix numbering.** `data-appendix` on a section marks it and every later page as an appendix held for questions. Open the appendix with a divider page (9.3, neutral-slides clause 4.10 *Appendix*) and put `data-appendix` on that divider. The footer counts the main deck, cover included, and stops before the appendix, whose pages count on their own, as `A1 / A8`. Without `data-appendix` the footer counts the whole deck, and a divider alone does not start appendix numbering.

9.5 **Body blocks spread between lead and takeaway.** Blocks are spread down the body. A first `p.lead`, one line under the title, stays with the title and an optional final `p.takeaway` near the bottom, and only the content between them shares the remaining height. The items of a `ul.notes` directly in the body or in a column of `two` (9.8) take that height first, up to one line between each pair. Related compact content under neutral clause 6.5 *Parts and panels* (report 5.5) goes in one wrapper so it moves as one block.

9.6 **One takeaway closes the page's content.** `p.takeaway` is the concluding line, at most one per page, as the last direct paragraph after the page's figure, table or other content: `<p class="takeaway">The concluding statement.</p>`. It works with or without a lead, takes the lead's type, spans the body and is centred.

9.7 **A deck's table is as wide as its contents.** A table is as wide as its contents, up to the width of its place, and stands in the middle of it. Its `p.table-head` starts at the table's left edge and its `p.units` ends at the right edge, and one longer than the table runs past the other edge, within the place. A `card` that holds only a table with its head and units is as wide as the table. `table.fill` takes the whole width of its place, and so does a table whose own style sets `table-layout: fixed`. `table` gives standard spacing, `table.dense` serves rows that outgrow it, and `table.tight` a wide numeric table whose cells must not wrap, as in `<div class="card"><table class="dense tight">…</table></div>`.

9.8 **card, grid3 and two lay out panels.** `card` is a boxed panel holding a short group of content. `grid3` holds three `metric` cards, each a large number over its label, optionally marked `win` or `lose`. `two` holds two columns of content and `card`, sharing the row's height: a column wrapped in a `div` spreads its blocks over it, while a `card` or `pre` alone in a column keeps its own height at the row's middle. A column whose `div` holds an `img`, an `svg`, a `figure` or a `table` stacks its blocks from the top instead, so the bullets that read a figure stay directly below it (neutral-slides clause 6.7) and two such columns start their figures at one height; a footnote in it stands at the column's foot. In a 1200px body `two` splits the width into 622px and 541px. An `img` or an `svg`, with or without lifted HTML, narrower than its place stands in the middle of it, set directly in the body, as a column of `two` by itself or in a column's `div`; one inside a wrapper of its own takes the wrapper's alignment.

9.9 **flow lays out four step blocks.** `flow` holds four `step` blocks, and `flow.cycle` has the last step feed the first. `p.feedback` carries feedback received, and `div.concerns` points raised about the work, a `<b>` label on its own line followed by a list or paragraph.

9.10 **Pages list their cited references bottom right.** Each page lists the references it cites, with their numbers, in small type at the bottom right of the body below the takeaway, one line each, their left edges aligned and the longest line ending at the body's right edge. A citation in a script or on a cover, contents or divider page stops the build.

9.11 **aside.script becomes the page's speaker notes.** One `aside.script` in a section is that page's speaker script. It becomes the PowerPoint notes and is left out of the PDF and the presentation view.

9.12 **Deck code is a chip, pre overflows.** `code` is drawn as a chip. `pre` is one box whose long lines overflow rather than wrap, and a `code` inside it drops the chip.

9.13 **An outline page marks the part about to begin.** An outline page is a body page, with its title bar, that lists the talk's parts. It is repeated before each part in place of a divider:

```html
<section data-layout="outline" data-title="Outline">
  <ul>
    <li>Background</li>
    <li>Method
      <ul>
        <li>Model</li>
        <li>Training</li>
      </ul>
    </li>
    <li>Results</li>
  </ul>
</section>
<section data-layout="outline" data-title="Outline" data-current="Method"></section>
```

Each outer `<li>` is a part, set large and bold after a square marker. One `<ul>` at the end of a part, after its own text, holds smaller unmarked subitems. `data-current` names the part about to begin by its own text, without its subitems, and that part is drawn in the skin's `--outline-current`. Without `data-current` no part is marked, as on an outline before the first part. An outline page that holds nothing repeats the list of the outline page before it, so the parts are written once. A name that matches no part, or a first outline page without its list, stops the build.

9.14 **A closing page ends the talk as the cover began it.** `<section data-layout="closing">` is drawn as the cover: its line stands in the band where the cover has the title and subtitle, and the author and meta lines of `<body>` stand under it. The line is "Thank you!", or what one `p.label` holds, as in `<section data-layout="closing"><p class="label">Questions?</p></section>`. It counts in the footer as the cover does. A deck has at most one closing page, as the last page before any appendix (9.4), and one anywhere else stops the build.

9.15 **A footnote stands at the foot of its column or body.** A mark `<sup class="fn">*</sup>` after words points to a footnote that opens with the same mark:

```html
<div class="two">
  <div>
    <ul class="notes">
      <li>Proof until the dough doubles.<sup class="fn">*</sup></li>
    </ul>
    <p class="footnote"><sup class="fn">*</sup> Strictly $V = V_0(1 + r)$, with $r$ the rise per hour.</p>
  </div>
  <div>…</div>
</div>
```

The mark is any text, such as `*`, `†` or `1`. The footnote is the last block of a column of `two` or of the body, before any takeaway, and stands at that box's bottom right in the references' small type, as wide as its words up to the box's width, its lines aligned left. The box spreads its other blocks as before, with the same room above the footnote as between them. Several footnotes follow one another there, each a `p.footnote` with its own mark, and stand a line each from one left edge. A footnote on words in a card stands outside the card, at the end of the body:

```html
<div class="two">
  <div class="card">
    <ul>
      <li>Proof until the dough doubles.<sup class="fn">*</sup></li>
      <li>Bake until it sounds hollow.<sup class="fn">**</sup></li>
    </ul>
  </div>
  <div>…</div>
</div>
<p class="footnote"><sup class="fn">*</sup> About an hour in a warm kitchen.</p>
<p class="footnote"><sup class="fn">**</sup> Tapped on its bottom crust.</p>
<p class="takeaway">Time follows the dough.</p>
```

A footnote may hold inline math. A mark may stand anywhere on its page, the lead and the takeaway included. Each mark on a page has one footnote on that page and each footnote a mark there, or the build stops, naming the page; a footnote in a card or with another block after it, one that does not open with its mark, and one that shares its mark with another on the page also stop the build, as does a mark or a footnote in a script or on a cover, contents, divider, outline or closing page.

9.16 **A caption stands under its picture.** A `figure` holds one picture, an `img` or an `svg`, and its `figcaption` after it:

```html
<figure>
  <img src="figures/loaf.png" alt="" style="max-height: 320px">
  <figcaption>Fig. 4(a) Height of the loaf through the bake.</figcaption>
</figure>
```

The figure stands where a picture alone may, directly in the body, as a column of `two` or in a column's `div`, takes the width of that place and moves as one block when the blocks are spread (9.5). Its picture stands in the middle of that width, as a picture alone does (9.8), and the caption stands under the picture in small type, its lines centred on the same middle and wrapping at the place's width. The picture's `max-height` leaves room for the caption. The caption's words are the content's own, and the deck adds no number, label or punctuation: a figure reused from a source writes the source's number if the page needs it, with a caption shortened from the source's own (neutral-slides clause 8.4 *Whose work it is*). A caption may hold inline math. A `figcaption` outside a figure, or a figure that holds anything but one picture and its caption after it, stops the build, naming the page.

9.17 **List items hang after a label or an arrow and stand apart.** The items of a body list stand further apart than the lines of one item, so an item of several lines shows where it ends. An item that opens with a label, at most 20 characters ending in a colon and a space as in `<li>Proof: leave the dough overnight</li>`, sets its later lines, wrapped or after a `br`, under the words after the label. The label may be in `<strong>`. The labels of one list take the room of the widest, so the words after them start at one place in every item. When the widest label is more than 4 em wider than the narrowest, each keeps its own room and an item's arrow lines start 1 em in from its first letter, so no gap opens after the short labels. A line of an item that opens with an arrow, `→` or `&rarr;`, sets its wrapped lines under the words after the arrow. The builder does both, so the content writes no mark or style for them. An item holding a second label, as a row of definitions does, and an item opening with a callout (3.7) are left as written. A footnote list (9.15) keeps its own spacing.

## Article 10. Reports

10.1 **A report flows in two A4 columns.** A report is a two-column paper on A4. The text of all sections runs on as one flow from column to column and page to page: a paragraph cut at the foot of a column goes on at the head of the next, and a list is cut between its items.

10.2 **The title block centres atop page one.** The title, `data-sub`, `data-author` and the lines of `data-meta` stand centred across the top of the first page.

10.3 **The builder numbers every non-abstract section.** `<section data-title="Abstract" data-abstract>` is the abstract, with an unnumbered head. Every other section is numbered by the builder, so `data-title` carries the name alone, and an `h3` in a numbered section is a numbered subsection. A section with `data-layout` stops the build, since contents and divider pages belong to a deck.

10.4 **Figures float to column tops in order.** A `figure` holds one `figcaption` with no number of its own. A figure holding a `table` is numbered as a table with its caption above, any other as a figure with its caption below. `figure.wide` spans both columns at the top of the next page, and wide figures stack there while they fill no more than 0.7 of it, the rest waiting for the page after. Any other figure or table stands at the top of a column, as LaTeX's `[t]` places it: at the top of the column it falls in while that column holds only figures, else at the top of the next, while the text goes on. Figures waiting for a column stack there in their order while they fill no more than 0.7 of it, so none comes before the place it is written and the numbers keep their order. On the first page a column's top is under the title block.

10.5 **p.eq holds a numbered display equation.** `p.eq` holds a displayed equation and takes its number at the right.

10.6 **References follow the last section.** The cited references are listed after the last section.

10.7 **Report code has no chip, pre wraps.** `code` is set in the text without a chip, and `pre` in the column with long lines wrapped at its edge.

10.8 **Reports have no lead or takeaway.** A report has no lead or takeaway line: `p.lead` is set as an ordinary paragraph and `p.takeaway` is not used.

10.9 **Report tables are drawn as booktabs.** A table is drawn as booktabs draws it, in 8pt: a heavy rule above and below, a light rule under the head and between `tbody` groups, and a short thin rule under each head cell that spans a group of columns. Neighbouring cells stand 9pt apart, and a figure or table stands 12pt from the text around it.

10.10 **Columns end on the text area foot.** Text is set 9pt on a 10.95pt line, and a `ko` document on an 11.78pt line, which sets 53 lines in a column. Paragraphs and lists of a section stand 3pt apart besides each paragraph's indent, and text under the figures at a column's top stands 20pt below them. Every column but those of the last page ends on the foot of the text area: what is left goes first, evenly, to the space between paragraphs and list items, up to 4pt more each, then above heads, around figures and under the title block or wide figures, up to 12pt more each. The last page's two columns end level. All of this is the report engine's, so every report skin has it.

10.11 **Heads stay with their first lines.** A section or subsection head stands with what can begin under it in the same column: two lines of a paragraph, all of a paragraph of three lines, or the first item of a list. Otherwise it goes on to the next column, and a section head right above a subsection head goes with it.

10.12 **Justified lines cap word and letter spacing.** A justified line opens no word space wider than two thirds of the text's size, 6pt in 9pt text. A justified Korean line spreads its slack over its Hangul letters and word spaces alike, a letter taking no more than `--letter-cap`, 0.05em, and the word spaces the rest. A Latin word, a number, a bracket or a citation in a Korean line is never opened between its letters.

10.13 **Chrome sets report lines once at build.** The pages are set once, when the report is built: headless Chrome pours the text into the columns, and every line it made is written into the file as a block of its own, with the column widths of every table. A justified line keeps the spacing Chrome spread it with, written as letter spacing between its Hangul letters and word spacing between its words, and is not justified by the browser again. Every line with word spaces also carries the width Chrome gave it, and a browser that advances a glyph or a formula a fraction of a pixel differently brings the line back to that width through its word spaces. A reader's browser, the review page, the layout check and the PDF all draw those lines and do not pour again. Building a report needs Chrome, or Edge on Windows.

## Article 11. Layout check reports

11.1 **layout() passes when errors is empty.** `layout(artifact=...)` checks the current document and `layout(artifact=..., page=...)` one page. It waits for the check. An empty `errors` means the current revision has no layout errors. `warnings` lists likely faults the check cannot confirm and is left out when there are none: a report column ending short of its foot (11.2); a document has none. The same call returns blocks and free space. Build failures appear as described in [README.md](README.md#with-a-template).

11.2 **Clipping and short last lines are errors.** The check reports clipped body content, title text outside the title bar or over an image in it, and on contents and divider pages overflow anywhere above the footer bar, using the scaled size of a contents list. On deck pages it reports a text block outside `pre` whose last line is no wider than six font sizes or a quarter of its widest other line, quoting that line's words, and overflowing lines in `pre`. On deck pages it also reports a figure narrower than its column, the body or a column of `two`, whose space on one side exceeds the other by a quarter of the column with nothing else drawn there beside it, naming the side and the empty width. On report pages it reports the same of a paragraph or list item outside the references, and a paragraph that runs on into the next column is judged by its last part against the lines of all its parts. It also reports a head standing at a column's foot without two lines of its text (10.11), and a paragraph or list item whose justified line opens a word space or its Korean letters past 10.12, naming the width and quoting the line. Under `warnings` it lists a column that ends more than 1pt above the foot of the text area on any page but the last (10.10), with how far. A document is checked like a report's column, with heads up to `h6` and without the column-foot warning.

11.3 **Overlapping or off-centre SVG labels are errors.** For inline SVG it reports shapes beyond the `viewBox`, borders of rectangles, circles, ellipses and polygons cut at the `viewBox` edge, empty space of a quarter or more of a side, overlapping labels, and labels beyond the sides of the rectangle they sit on, naming the side and the excess. It reports a label whose letters' middle stands more than 0.5px from the middle of the shape it is set on, naming how far across and down, and 5.6 is the remedy. A label is taken as set on a rectangle, circle or ellipse when it is centred (`text-anchor="middle"` or `data-center`), it is the only label in that shape and nothing else is drawn inside it, and the shape is at most five times as tall as its letters. It reports a callout in text whose digits' middle stands more than 0.5px from its ring's middle down, or 1px across, which happens only when its spacing or face is restyled. A figure's callout is a label on its ring, not on the rectangle it is set on. It reports an arrowhead whose tip stops within 0.2 of a label's font size of that label's letters, unless the label sits in a shape the head stops outside, such as a sign in a circle.

11.4 **Connectors must not cross labels or connectors.** Connector errors cover an arrowhead or the line just before it over a label or crossing another connector, endpoint joins and lines along one another excepted. A separate error names the box and existing connection when a return arrow running left or up enters an occupied side while another side is unused. Another reports a short detour around a box and names a permitted side with a straight route clear of connectors, labels and boxes. A step that joins facing sides of two boxes and turns in the gap between them is not a detour.

11.5 **foreignObject HTML is checked like labels.** For the HTML of a `<foreignObject>` it reports a letter whose ink crosses a label's letters, a descender running into the label under it included, and a line past the sides of the rectangle it sits on, as for labels. The `<foreignObject>`'s own box is not a limit.

11.6 **Overfull wrapped and fitted labels are reported.** A wrapped label past `data-max-lines` reports `needs N lines, box allows M`. A fitted label past `data-fit-stretch` reports such as `is loose in 196x92 at 12px`, and one no size fits such as `does not fit 196x92 at 10px`.

11.7 **Words a guideline bans are errors.** When a guideline the artifact follows has a `banned-words.yaml`, the check reports each of its words a page shows, such as `page 3 text uses "부풀린" in "다시 부풀린 반죽". Write "발효" instead`. Rewrite the line with the words it gives. Put `data-allow-banned` on an element only when the requester wants the word kept there.

## Article 12. Documents

12.1 **A document is one column on A4.** A document is one column on A4 (210 × 297 mm) with margins of 25.4 mm on every side, set as a word processor sets one. A paragraph cut at a page's foot goes on at the head of the next, and a list is cut between its items. A head stays with two lines of what follows it. A table and a figure move to the next page whole. Nothing floats, and no page is stretched to end on its foot. An imported document takes the received file's page size and margins, 12.6.

12.2 **The content file holds blocks in order.** The content has one `<title>` and one `body` whose blocks stand directly in it in the order they are read: `h1` to `h6`, `p`, `ul`, `ol`, `table`, `figure`, `pre`, a `div` wrapping blocks that belong together, and `<hr class="page-break">` where the next block starts a new page. A `header` and a `footer` in the `body` repeat on every page, at most one of each (a second stops the build), and `<span class="page-number"></span>` in either shows the page's number. `data-lang` and `data-tables` (only `plain`) are used as in Articles 2 and 4. `data-author`, `data-meta` and `section` are not used, and `section`, `aside.script`, `cite`, `ol.references` and an `hr` that is not a page break stop the build.

12.3 **The builder adds no text.** A document has no section number, no "Table N:" or "Figure N:" label, no title block, no references heading and no equation number. A heading, a caption and an equation carry the text the content gives them, and the blocks keep the order of the content.

12.4 **Export DOCX keeps each part editable.** Export DOCX writes the document's blocks one for one, and every run states its own face, size, colour and marks, so no style of Word's template shows through.
- A heading becomes Heading 1 to 6 and a figure's or table's caption becomes Caption.
- A list is numbered by Word, one definition for each list, so a list cut by other blocks keeps counting, and one for each list nested in it, which takes its own format and starts again. Two lists nested one after the other in an item are two lists, and the second starts again. `hangul` is numbered 가, 나, 다 and `hangul-consonant` ㄱ, ㄴ, ㄷ, and the other `list-style-type` values their Word forms.
- A table keeps its merges, its borders, its fills, where a cell sets its text from top to bottom and the widths of its columns, the gap above it and the padding inside its cells, and its head rows repeat on each page.
- An image is embedded at the size the page draws it, scaled down to fit its line, list item, cell or the page body when it is larger, keeping its shape; one in a header or footer fits its area, or the body when the area is under one line. Its path is read from the project folder, wherever the document is, by the build that sets the pages as by the page, so a wrong path draws nothing in either. Images are taken as Export HWPX takes them (12.5): PNG, JPEG, GIF and BMP as they are, and WebP, AVIF or TIFF converted to PNG; a JPEG Word does not read, such as a CMYK one, is written again as PNG. A broken or cut file, or one over the pixel limit, is left out, and the export counts the pictures left out, by reason, shows them after Export DOCX in the ⋯ menu, and returns them in `notes` from `POST …/export/docx`.
- Math and inline SVG become pictures, drawn at three times the page's resolution.
- A link keeps the page's colour and underline. A link to a place in the page (`href="#…"`) is plain text in that look.
- A callout becomes the circled digit of its number in its colour, at the size of the text around it. A list item it opens has no label in Word, and a tab takes its words to the item's hanging indent.
- The header and the footer are Word's, and a page number in either is a `PAGE` field.
- A serif run is set in Times New Roman with Batang for East Asian text, a sans run in Arial with Malgun Gothic, and code in Consolas with Malgun Gothic (`FACES` in `html_mcp_web/docx_export.py`). The East Asian face is set on every run.

12.5 **Export HWPX keeps each part editable in Hangul.** Export HWPX writes the same blocks as 12.4, with these differences.
- A heading becomes 개요 1 to 6, with no outline number of its own and no offset for one, and a caption becomes 캡션. Korean lines break between words (어절).
- A list is numbered by Hangul's paragraph numbering, one definition for each list and each list nested in it, so a second sub-list in an item starts again. `hangul` is numbered 가, 나, 다 and `hangul-consonant` ㄱ, ㄴ, ㄷ, and a bullet of one character is Hangul's bullet of that character. A style Hangul lacks, such as `decimal-leading-zero`, is numbered with digits, and the alphabetic and roman styles take Hangul's forms. A longer marker is written as text before the item, and an item whose marker is `none` or empty has no number or bullet.
- A list item starts where the page draws its marker, and its lines align after the label as Hangul aligns them.
- A table stands in its line as a character and moves whole, as on the page, unless the export's estimate of its height is more than half the page body. Then it flows and splits between rows and, inside a row, between its lines, repeating its head rows, unless its head covers every row or a page cannot hold the head and one more row: such a table repeats no head, as Hangul cannot split it otherwise. A table the estimate kept whole is still flowed when python-hwpx's own check finds it taller than the page body. A table that opens the document stands in its first paragraph, with no empty line before it. A column narrower than Hangul draws is widened from the widest column, and the cell side padding is lowered when the columns cannot hold it.
- A border takes the nearest line width Hangul offers.
- An image of PNG, JPEG, GIF or BMP is embedded as it is, and one of WebP, AVIF (when the installed Pillow reads it) or TIFF is converted to PNG, turned as its EXIF orientation says, up to 40 million pixels. A JPEG or PNG that carries an orientation is turned by it and written again with its colour profile and without the tag, since Hangul ignores the tag. A JPEG of more than 40 million pixels is decoded at a half, a quarter or an eighth of its size to turn it, so a 48 megapixel phone photo is kept; a PNG of that size is embedded as it is. Any other image, a broken or cut file, or a converted one over that limit is left out. The export counts the pictures left out, by reason, shows them after Export HWPX in the ⋯ menu, and returns them in `notes` from `POST …/export/hwpx`. A picture is scaled down to fit its line, list item, cell or the page body when it is larger, keeping its shape. A picture in a header or footer fits its area, or the body when the area is under one line.
- A link is Hangul's hyperlink field.
- The page number is Hangul's own.
- A serif run is set in Times New Roman with 함초롬바탕, a sans run in Arial with 함초롬돋움, and code in Consolas with 함초롬돋움, naming Courier New as the substitute where Consolas is missing (`FACES` and `SUBSTITUTES` in `html_mcp_web/hwpx_export.py`).
- The file is written whole, and only after python-hwpx's validation and open check pass.

12.6 **An imported document keeps the received file's look and structure.** `html-mcp-web import` and the ⋯ menu's Import make a document of a received `.docx`, `.hwpx` or `.hwp` ([README.md](../README.md)), whose content is written in the vocabulary below in place of 12.2. The build compares the content with what the import wrote and stops on most changes the export could not write back, which `layout()` shows as `build_error`; the export refuses the rest, named below. Either names every block it refuses, by its address and the first 40 characters of its text, and the export then writes nothing.
- `data-src` is the address in the received file of a block, a cell, the header, the footer, a locked item or a field. `data-run` on a `span` is one received run, or a group of them, of its paragraph, and the span's `style` holds the marks the page draws of it. `data-field="text"` is a fill-in field and `<input type="checkbox" data-field="checkbox">` a checkbox, whose `data-caption` is the caption Hangul draws beside a check button. `<span data-label>` is a list label the received numbering draws, `<span data-tab></span>` a tab and `<br>` a line break.
- `data-locked` marks what the page shows and the export keeps as received, by its kind: `tracked insertion` and `tracked deletion` (Word's, the deletion struck through), `tracked change` (a Hangul paragraph holding one, locked whole), `comment`, `field`, `link`, `bookmark`, `footnote`, `endnote`, `picture`, `drawing`, `text box`, `chart`, `equation`, `OLE object`, `form control`, `table` (where a Hangul table stands in its paragraph), `page break`, `page number` (in the Read view of a Hangul file), `section settings`, `hidden text` (a hidden Word run, which shows nothing), `joined paragraph` (two Word paragraphs the first one's hidden mark joins into one, locked whole) and `mark` (anything else the file holds there).
- The body's `data-page` is the received page in mm (width, height, the top, right, bottom and left margins, the header and footer distances), and its `data-look` the received defaults (face, size, line pitch, space before and after, alignment). Neither changes.
- A span's `style` holds only the marks the page draws: `font-weight` (700 or 400), `font-style` (italic or normal), `text-decoration` (underline, line-through, both or none), `color` (#RRGGBB), `font-size` (pt), `vertical-align` (super, sub or baseline) and `background-color` (#RRGGBB, a highlight or shading). The file keeps the rest of a received run's format, such as its face, which the page does not show. Restyle a run by its span's `style`, or a word by wrapping it in `b`, `strong`, `i`, `em`, `u`, `sup` or `sub` or in a `span` with such a `style`. A wrapper adds its lines to the run's and its ground covers the run's, so to take a line or a ground off one word, split the run's span and write the word as a sibling `span` with the same `data-run` and no such declaration.
- Edit text inside a run's span, and it takes that run's whole format. Text written outside every span, and a new paragraph's text, shows in the defaults of `data-look` with the marks it is given, and the export writes it with those marks and, of the nearest received run (for a new paragraph, its source paragraph's), only its face, language, width, letter spacing and kerning (Word's `w`, `spacing` and `kern`, Hangul's `ratio`, `spacing` and `relSz`) and Word's complex-script size, never its strike, hiding, highlight, caps, effects, baseline offset or border. The page does not show that inherited face.
- A Word run whose format is another author's tracked format change keeps its look: the export refuses to restyle it, and text typed in its span is written as a run of its own, outside the revision.
- Never change or move `data-src`, and never edit inside, move or remove a locked item. A run's text may be deleted whole, its span with it, and a changed `data-run` is refused at export. An edited locked item still builds, is a `layout()` error and is refused at export; a moved or removed one stops the build. A paragraph's `style` holds the received alignment, indent, space before and after and line pitch as the page draws them, and does not change. A received list label does not change and is not removed.
- Blocks keep their received order. A received block moved, or copied with its `data-src` into another container (the body, a cell, the header or the footer), stops the build. A copy is a new block only once it carries neither the `data-src` nor any `data-run`, locked item or field of what it copies.
- Add a paragraph as a `<p>` without `data-src`, its text in no `data-run` span, beside the received paragraph it should look like. It takes the format of the nearest received paragraph before it in its body, cell, header or footer, else the one after, and repeats that paragraph's `style` exactly. After a heading (Word's outline level, Hangul's 개요) it is body text and takes the format of the nearest paragraph after it that is no heading; with none, the build stops. It carries a list label only after a paragraph that has one, and then continues its numbering; without a label after a numbered paragraph it is written without numbering. Add a row as a `<tr>` without `data-src` of as many cells, with the same spans, as the received row it is cloned from, the nearest before it, else after it; each new cell holds paragraphs without `data-src` or `data-run`, each repeating the `style` of the paragraph in that row's cell at its place. No table, locked item, field, header or footer is added.
- Delete a paragraph, a row or a table by removing it. Deleting one that holds a locked item or a field stops the build. The export refuses to delete a table's last row (delete the table), the last paragraph of a cell, a header or a footer, and a paragraph holding the section's settings, its header or its footer (clear its text).
- Fill a field by writing its span's text, and a checkbox by setting or removing `checked`; `data-name`, `data-caption`, `data-placeholder` and `data-choices` stay. The page draws no marks on a field, and a filled one keeps the form's own bold, italic, underline, colour and script, without the strike, hiding or ground of the value it replaces. A field with `data-choices` is a Word dropdown and takes one of them. A Word combo box is a field without choices and takes any text, and a legacy text field takes at most its maximum length. A field the export cannot fill is a locked `field`: one bound to data, locked for content by its author, computed (a date, a time or a calculation), disabled, or a Hangul 누름틀 marked not editable.
- The export also refuses: a size off the format's step (Word's half points, Hangul's hundredths), another look Word or Hangul cannot hold, a new paragraph between two joined paragraphs or after a paragraph whose mark alone is hidden, a new block placed inside a control Word fills itself, an edit, a new block or a deletion inside another author's tracked change in Hangul, a table deleted from a tracked range, a row added or deleted where a merged cell spans rows, a value outside a dropdown's choices or past a field's length, and text sharing a Hangul text element with a mark.
- No math is drawn, so `$` is text and 6.1 does not apply. No class, skin rule, element or style outside this vocabulary is used: the build stops on it, since the export could not write it.
- The layout check (11.2) judges only blocks the agent changed or added, and in a received paragraph the agent changed only the text the edit wrote: the runs it changed, the text it typed and the fields it filled. A received block keeps the layout its file gives it, and a received picture or table wider than the text area is not reported.
- An `.hwp` is converted to `.hwpx` by python-hwpx, which may lose parts: the import names them and goes on only with `--accept-loss` or the owner's confirmation on the page, and the document exports as `.hwpx`.
- Export PDF prints an imported document on A4 sheets, whatever its received page size.

12.7 **Export of an imported document writes back only what changed.** An imported document exports only to its received format: Export DOCX writes a `.docx` and Export HWPX a `.hwpx`, for a received `.hwpx` or `.hwp`. The export rewrites only the paragraphs, rows, fields and checkboxes that changed, keeps every other part and element of the received file byte for byte, and returns the received file unchanged when nothing changed.
