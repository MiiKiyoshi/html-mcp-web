// The window kept at its own size under a trackpad's pinch, from before the page is drawn. Over a
// document whose pages take the pinch (page/zoom.js) it zooms the artifact. Until that document has
// come, and over the slide previews or a received file's editor, the browser magnified the whole
// window, which Safari keeps over a reload. A window magnified in some other way is brought back
// by a pinch. Safari sends a pinch as gesture events and takes the whole of one whose start is not
// refused, telling the page nothing more of it, so the start is refused while the window has its
// own size. The other browsers send a wheel turned with ctrl held, in steps smaller than a mouse's
// notch, and those that magnify are refused.
//
// htmlMcpHoldSize(doc) keeps it in a frame's document: each frame of the page is given to it here
// as it loads, and the artifact's by page/deck.js as soon as its document begins.
// htmlMcpHoldSize.zoomed() is whether the window is magnified: read here from this page's own
// viewport, until page/zoom.js puts pageIsZoomed of shared/page-zoom.js in its place, which knows
// it of a window this page is framed in too.
//
// A classic script that imports nothing, run from the head before any module (index.html).
(function () {
  var held = new WeakSet();
  window.htmlMcpHoldSize = function (doc) {
    if (doc === null || held.has(doc)) return;
    held.add(doc);
    doc.addEventListener("gesturestart", function (event) {
      if (!window.htmlMcpHoldSize.zoomed()) event.preventDefault();
    }, { passive: false });
    doc.addEventListener("wheel", function (event) {
      if (event.ctrlKey && event.deltaMode === WheelEvent.DOM_DELTA_PIXEL
          && event.deltaY < 0 && event.deltaY > -40) event.preventDefault();
    }, { passive: false });
  };
  window.htmlMcpHoldSize.zoomed = function () { return window.visualViewport.scale > 1.01; };
  window.htmlMcpHoldSize(document);
  document.addEventListener("load", function (event) {
    if (event.target.tagName === "IFRAME") window.htmlMcpHoldSize(event.target.contentDocument);
  }, true);
})();
