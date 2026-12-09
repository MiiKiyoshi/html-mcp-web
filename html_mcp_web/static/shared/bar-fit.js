// A bar of one row that gives way a step at a time while it would spill over its edge. Each
// step is a class on the bar, which the page's own style sheet gives a narrower form, and the
// steps are taken in the order given, as many as the bar needs. The bar's words stay on one
// line each (white-space: nowrap in its style), so that a bar with too little room spills
// rather than breaks a label, which is what is measured.
//
// Shared by the review pages. It is written in tex-mcp-web, and scripts/share_page.py copies
// it to the others. A copy is never edited by hand.

// Keeps *bar* fitted with *steps*: again whenever it, or one of the parts it holds now, changes
// width, as when a button comes or goes or Settings changes the text size.
export function keepBarFitted(bar, steps) {
  const fit = () => {
    bar.classList.remove(...steps);
    for (const step of steps) {
      if (bar.scrollWidth <= bar.clientWidth) break;
      bar.classList.add(step);
    }
  };
  const watch = new ResizeObserver(fit);
  watch.observe(bar);
  for (const part of bar.children) watch.observe(part);
}
