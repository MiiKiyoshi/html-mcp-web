# Developing a skin

Copy `templates/neutral-slides` and edit `skin.css`. The variables a skin may set are
listed at the top of two files: `html_mcp_web/kits/components.css` holds the ones every
template reads (`--accent`, `--paper`, `--line`, `--muted`, …), and
`html_mcp_web/slides/skeleton.css` the ones only a slide has (`--primary`, the title bar
and body box measurements `--tbar-height`, `--body-height`, `--body-padding`, …, and the
footer bar). A skin restates only what it changes.

Chrome images go through named slots declared in `skin.json`, so the builder places
them and the skin only styles them:

| slot | where |
|---|---|
| `cover_band_ornament` | top right of the cover band |
| `cover_band_left`, `cover_band_right` | inside the cover band |
| `cover_bottom_left` | stacked at the cover's bottom left (list allowed) |
| `tbar_logo` | right of the title bar |
| `page_bottom_left` | stacked at a body page's bottom left (list allowed) |
| `full_bottom_left` | same, on full-bleed pages (defaults to `page_bottom_left`) |
| `full_art` | filling a full-bleed page behind its content |

The body box may extend to the footer bar. For chrome that rises into the body from the
bottom left, set `--bottom-left-width` to the distance from the page's left edge to the
chrome's right edge, and `--bottom-left-height` to how far it rises above the body box's
bottom edge. The body reserves that height below its content across the full width, with
the references in that strip to the right of the chrome. Both values default to
`0`. The layout check reports content text that overlaps chrome in a page corner.

`--font` names a deck skin's faces, without a generic family at its end: the CJK face the builder embeds for a Korean deck follows it, before the system's. A report skin names its Latin faces in `--serif-face` and `--sans-face` the same way.

`footer_label` and `cover_footer_label` put text at the right of the footer bar;
`font_links` adds `<link>` or `<style>` tags to the head. The document's language comes
from the content's `data-lang`, not the skin. Images are embedded as data URIs, so the
built file opens anywhere.

A skin can carry its own body face. Put the `.woff2` files under `fonts/` and declare
them in `skin.css` with `@font-face { src: url(fonts/NAME.woff2) format("woff2"); }`;
the builder embeds each file as a data URI, the way it embeds KaTeX's fonts, and the
deck then wraps text identically on every machine that opens it. That is also what
lets the review server's layout check speak for what the reader will see: left to the
reader's own fonts, a line that fits on one machine folds on another. Subset the face
to the characters decks use (`fontTools.subset` writes woff2) so two weights stay near
1 MB rather than 10. Code is set in `--mono`, which names Deck Mono, a subset of Noto
Sans Mono that the builder embeds whenever a document sets code. A skin that sets
`--mono` to another face embeds that face the same way.

The pptx export rebuilds every deck the same way from its rendered HTML, so a skin needs
no pptx of its own; its look already lives in `skin.css`, and the ground, title bar, logos and footer
it draws become the file's slide layouts, one for each kind of page. The only thing `skin.json` can
add for pptx is the deck font, so the file renders the same on a machine that lacks it:

```json
"pptx": {
  "fonts": {"family": "Noto Sans KR", "regular": "fonts/NotoSansKR-Regular.ttf", "bold": "fonts/NotoSansKR-Bold.ttf"}
}
```

`fonts` names static TrueType files beside `skin.json` (`regular`, `bold`, `italic`,
`boldItalic`, any subset) that the export subsets, embeds, and sets every run in as
`family`. The browser-side `.woff2` under `fonts/` cannot serve here because PowerPoint
reads only TrueType outlines (glyf) from a static file, so a skin keeps the `.ttf` next
to its `.woff2`. Without `fonts`, runs are set in Arial and nothing is embedded.
`html-mcp-web` documents the export under "PPTX export" in the repository README.

The neutral skins in this directory carry no organization identity, and the repository
test `tests/test_repository_is_neutral.py` keeps it that way: a private skin lives
under `~/.config/html-mcp-web/templates/` and is never committed here.

## Report skins

A report skin is a folder holding `skin.css`, which names the faces and colours of the
paper, and `fonts/` with the `.woff2` files it declares, as `templates/neutral-report` does.
Its `build.py` calls `html_mcp_web.report.build` with the folder. The frame, the measures
and the pour come from `html_mcp_web/report/skeleton.css` and the engine's script, which
`skin.css` follows: a skin can restate a measure, but the pour, the columns ending on
their foot, the spacing it spreads and the balanced last page are the engine's and hold
under every skin.

## Document skins

A document skin is a folder of the same kind, as `templates/neutral-document` is: `skin.css`
names the faces and colours of the page, `fonts/` holds the `.woff2` files it declares, and
its `build.py` calls `html_mcp_web.document.build` with the folder. The frame and the
measures come from `html_mcp_web/document/skeleton.css`, and the pour is the report's, one
column a page, which `skin.css` follows: a skin can restate a measure, but the builder adds
no text of its own under any skin (KITS 12.3). Export DOCX and Export HWPX read the page as
the skin draws it, so a skin sets its look in `skin.css` alone and needs nothing for Word or
Hangul, whose faces are those of KITS 12.4 and 12.5.
