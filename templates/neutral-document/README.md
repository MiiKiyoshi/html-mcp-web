# Neutral document template

A one-column document on A4, set the way a word processor sets one by default: margins of
25.4 mm on every side, a header and a footer 12.7 mm from the page's edges, 11 pt serif
text and sans heads. It exports to Word and Hangul.

```bash
python3 build.py <content.html> <document.html>
```

The frame is the document engine's (`html_mcp_web/document`) and the pour is the report's:
this folder is a skin, holding `skin.css` with its faces and `fonts/`. The builder writes
the blocks as one flow, and a script pours it one column a page.

## Content

The content is an HTML file with one `<title>` and one `body`, whose blocks stand directly
in the `body` in the order they are read: `h1` to `h6`, `p`, `ul`, `ol`, `table`,
`figure`, `pre`, a `div` wrapping blocks that belong together, and `<hr class="page-break">`
where the next block starts a new page. A `header` and a `footer` in the `body` repeat on
every page; a `<span class="page-number"></span>` in either shows that page's number. The
body's `data-lang` names the language the content is written in (`en` when left out), and
`data-tables="plain"` draws every table as a paper does.

The builder numbers and labels nothing. A heading, a caption or an equation carries only
the text the content gives it, with no section number, no "Figure 1:" or "Table 1:", no
title block, no references heading and no equation number, and every figure and table
stays where the content puts it.

## An imported document

A document made from a received `.docx`, `.hwpx` or `.hwp` by `html-mcp-web import` or the
menu's Import keeps the received file's page, look and structure, and exports back to its
format only, changing only what was edited. Its content follows [KITS.md](../KITS.md) 12.6
in place of the Content section above: edit text inside the received runs, restyle only with
the marks 12.6 lists, fill the fields and checkboxes, and add paragraphs and rows beside the
received ones they should look like, without `data-src` or `data-run`. Leave `data-src`, the
locked items, the list labels and each paragraph's `style` as received. The layout is Word's
or Hangul's and the layout check judges only changed blocks, so do not reword received text
to clear a finding. Keep a form's own numbering and blanks, and answer the owner's comments
by editing text, never by restyling it. The neutral-document guideline says the same in
Article 10.

## Faces

The faces in `fonts/` are Libertinus Serif and Sans, subset to Latin, Greek and the
common symbols, under the SIL Open Font License in `fonts/LICENSE`. Hangul is not in them:
a Korean document is set in the Noto CJK KR faces the builder embeds.

Export DOCX names Times New Roman and Batang for serif text, Arial and Malgun Gothic for
sans, and Consolas for code. Export HWPX names Times New Roman and 함초롬바탕 for serif text,
Arial and 함초롬돋움 for sans, and Consolas and 함초롬돋움 for code.
