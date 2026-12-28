// The window kept at its own size under a trackpad's pinch, from before the page is drawn. Over a
// document whose pages take the pinch (page/zoom.js) it zooms the artifact. Until that document has
// come, and over the slide previews or a received file's editor, the browser magnified the whole
// window, which Safari keeps over a reload. The steps of a pinch that magnify are refused, and
// those that shrink are left to the browser, so a window magnified in some other way is brought
// back. Safari sends a pinch as gesture events, whose scale is counted from where the fingers
// began, and the other browsers as a wheel turned with ctrl held, in steps smaller than a mouse's
// notch.
//
// htmlMcpHoldSize(doc) keeps it in a frame's document: each frame of the page is given to it here
// as it loads, and the artifact's by page/deck.js as soon as its document begins.
//
// A classic script that imports nothing, run from the head before any module (index.html).
(function () {
  var held = new WeakSet();
  window.htmlMcpHoldSize = function (doc) {
    if (doc === null || held.has(doc)) return;
    held.add(doc);
    doc.addEventListener("gesturechange", function (event) {
      if (event.scale > 1) event.preventDefault();
    }, { passive: false });
    doc.addEventListener("wheel", function (event) {
      if (event.ctrlKey && event.deltaMode === WheelEvent.DOM_DELTA_PIXEL
          && event.deltaY < 0 && event.deltaY > -40) event.preventDefault();
    }, { passive: false });
  };
  window.htmlMcpHoldSize(document);
  document.addEventListener("load", function (event) {
    if (event.target.tagName === "IFRAME") window.htmlMcpHoldSize(event.target.contentDocument);
  }, true);
})();
