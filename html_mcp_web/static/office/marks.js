// Marks laid over the page an editor draws, for a few seconds: the editors draw on a canvas and have
// no marks that are not the document's.

const MARK_MS = 4000;
const COLOR = 'rgba(255, 196, 0, .35)';

/** The marker over the element *over* (its id) of the window *win*. Its function takes what gives the
 * places to mark now, each {left, top, width, height} on that window's screen, asked again as the reader
 * scrolls. */
export function marker(win, over = 'id_main_view') {
  let layer = null;
  function clear() {
    layer?.remove();
    layer = null;
  }
  function mark(places) {
    clear();
    const own = layer = win.document.createElement('div');
    own.className = 'html-mcp-marks';
    const end = performance.now() + MARK_MS;
    const draw = () => {
      if (layer !== own) return;
      if (performance.now() > end) {
        clear();
        return;
      }
      const view = win.document.getElementById(over).getBoundingClientRect();
      own.style.cssText = `position:fixed;overflow:hidden;pointer-events:none;z-index:5;left:${view.left}px;top:${view.top}px;width:${view.width}px;height:${view.height}px`;
      own.replaceChildren(...places().map(({ left, top, width, height }) => {
        const one = win.document.createElement('div');
        one.style.cssText = `position:absolute;background:${COLOR};left:${left - view.left}px;top:${top - view.top}px;width:${width}px;height:${height}px`;
        return one;
      }));
      win.requestAnimationFrame(draw);
    };
    win.document.body.append(own);
    draw();
  }
  return { mark, clear };
}
