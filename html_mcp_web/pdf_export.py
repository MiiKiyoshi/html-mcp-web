"""Print the reviewed artifact, or one figure of a report, to a PDF in headless Chrome.

The artifact URL already carries the print CSS (artifact.css @media print
places each section.page on its own fixed-size sheet), so printing on sheets of
the layout's page size yields the artifact exactly as the Print button would
in a browser that honors @page size.

Requires Chrome or Edge; callers surface the FileNotFoundError message to the
user instead of crashing.
"""
from .chrome import chrome, wait_loaded

# A sheet's width and height in inches: a slide is 1280 by 720 CSS pixels, at 96 to the inch,
# and a report's page is A4. Chrome rounds a sheet's size to three-hundredths of an inch, and
# a slide given as 33.867 by 19.05 cm comes out 1.3 px wider, so each size is the exact one.
PRINT_PAGE_INCHES = {
    "slides": (1280 / 96, 720 / 96),
    "report": (21.0 / 2.54, 29.7 / 2.54),
    "document": (21.0 / 2.54, 29.7 / 2.54),
}


def print_artifact_pdf(artifact_url: str, layout: str) -> bytes:
    width, height = PRINT_PAGE_INCHES[layout]
    with chrome() as page:
        page.navigate(artifact_url)
        # A font that never arrives does not stop the print: it is the page as far as it got.
        try:
            wait_loaded(page)
        except TimeoutError:
            pass
        return page.print_pdf(width, height)


# The drawing of report figure N, alone in the document: the figure whose caption reads
# "Figure N:", its svg with the HTML lifted over it and without the caption. The rest of
# the body is removed, so that none of its text reaches the PDF, where a reader could
# select and extract it. The head stays, so the faces and the kit's styles stay. The
# drawing keeps the size and the inherited text style it was set at, and the sheet is its
# svg's box. Returns the sheet's width and height in CSS pixels, or why there is none.
ISOLATE_FIGURE = """
// A report's figure is found by its caption number. A document has none: its figure is the
// Nth drawing, over the built pages in document order, a figure holding a table not counted.
const labelled = arguments[1];
const label = labelled ? `Figure ${arguments[0]}:` : `drawing ${arguments[0]}`;
const figures = [...document.querySelectorAll(labelled ? 'figure' : 'main.pages figure')];
const figure = labelled
  ? figures.find((candidate) => candidate.querySelector('.caption-label')?.textContent.trim() === label)
  : figures.filter((candidate) => !candidate.querySelector('table'))[arguments[0] - 1];
if (!figure) return labelled ? `no figure is captioned "${label}"` : `the document has no ${label}`;
const drawing = figure.querySelector(':scope .svg-html') ?? figure.querySelector(':scope svg');
if (!drawing) return `${label} holds no svg`;
// The sheet is the svg's box. The HTML lifted over it stays where it was on the drawing,
// whose own box may be wider: a figure's column.
const svg = drawing.matches('svg') ? drawing : drawing.querySelector(':scope > svg');
const outer = drawing.getBoundingClientRect(), inner = svg.getBoundingClientRect();
const scale = outer.width / parseFloat(getComputedStyle(drawing).width);
const width = inner.width / scale, height = inner.height / scale;
const holder = document.createElement('div');
for (const name of ['font-family', 'font-size', 'font-weight', 'font-style', 'line-height', 'color',
                    'letter-spacing', 'word-spacing', 'font-variant-numeric', 'font-variant-ligatures'])
  holder.style.setProperty(name, getComputedStyle(drawing.parentElement).getPropertyValue(name));
holder.lang = drawing.closest('[lang]')?.lang ?? document.documentElement.lang;
holder.style.width = `${width}px`;
holder.style.height = `${height}px`;
holder.style.overflow = 'hidden';
drawing.style.width = `${outer.width / scale}px`;
drawing.style.height = `${outer.height / scale}px`;
drawing.style.margin = `${(outer.top - inner.top) / scale}px 0 0 ${(outer.left - inner.left) / scale}px`;
holder.append(drawing);
document.body.replaceChildren(holder);
const sheet = document.createElement('style');
sheet.textContent = `@page { size: ${width}px ${height}px; margin: 0 }
html, body { margin: 0; padding: 0; width: ${width}px; height: ${height}px; overflow: hidden; background: #fff; }`;
document.head.append(sheet);
return [width, height];
"""


def print_figure_pdf(artifact_url: str, number: int, labelled: bool = True) -> bytes:
    """Report figure number's drawing as a PDF of one sheet its own size, its text vector
    text in the document's embedded faces. A document's figure, with labelled false, is its
    number'th drawing, as the pages hold them."""
    with chrome() as page:
        page.navigate(artifact_url)
        try:
            wait_loaded(page)
        except TimeoutError:
            pass
        size = page.execute_script(ISOLATE_FIGURE, [number, labelled])
        if isinstance(size, str):
            raise ValueError(size)
        return page.print_pdf(size[0] / 96, size[1] / 96)
