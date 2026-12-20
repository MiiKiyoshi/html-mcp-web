// Whether the page is inside a host's frame, set on the page's root before it is drawn: the
// class `embedded` when labdeck frames it, which names its frame labdeck-dark or labdeck-light,
// or when the address carries ?embedded=1, which any host may add. In a host's frame the page
// draws its artifact tabs as the host's second row of tabs, under the host's own tabs, and
// leaves out what the host's bar already shows (style.css). labdeck shows a bar of tabs of its
// own only in a window 900 px wide or wider; a frame cannot measure its host's window, but its
// outerWidth is the browser window's, so `embedded-wide` marks a window that wide. Narrower,
// the page's tabs are the only ones on screen and keep their usual look.
//
// A classic script that imports nothing, run from the head before any module (index.html).
(function () {
  var framed = window.parent !== window && /^labdeck-(dark|light)$/.test(window.name);
  var asked = new URLSearchParams(location.search).get("embedded") === "1";
  if (!framed && !asked) return;
  var root = document.documentElement;
  root.classList.add("embedded");
  var wide = function () {
    root.classList.toggle("embedded-wide", (window.outerWidth || window.innerWidth) >= 900);
  };
  wide();
  window.addEventListener("resize", wide);
})();
