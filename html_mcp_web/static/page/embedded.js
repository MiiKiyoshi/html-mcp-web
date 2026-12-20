// The address and the host's frame follow the artifact shown. Once the reader switches, or when
// it named one, the address keeps ?artifact= for the artifact on screen, so a reload or a copied
// link opens it again; only that parameter changes, the others staying as they were. Inside a frame, the page tells
// its host each artifact it shows, on load and on every switch, with a message
// { type: "html-mcp-artifact", alias, kind } posted to the host's own origin alone, read from
// location.ancestorOrigins or, where a browser has none, the referrer's origin (labdeck's frame
// sends its origin as the referrer). A host whose origin cannot be told is told nothing. kind is
// "document", "slides" or "paper". README.md, "Inside another page", documents the message.
//
// shownArtifact(alias, layout, switched) does both, switched when the reader chose the artifact.

export const HOST_MESSAGE = "html-mcp-artifact";

// What the host was last told, so a state that changes nothing of it tells it nothing again.
let told = null;

function hostOrigin() {
  if (window.parent === window) return null;
  const ancestors = location.ancestorOrigins;
  if (ancestors && ancestors.length > 0) return ancestors[0] === "null" ? null : ancestors[0];
  try {
    return document.referrer ? new URL(document.referrer).origin : null;
  } catch {
    return null;
  }
}

export function shownArtifact(alias, layout, switched = false) {
  const address = new URL(location.href);
  // An address that names no artifact is left so until the reader switches: the page opened at
  // its plain address stays there.
  if ((switched || address.searchParams.has("artifact")) && address.searchParams.get("artifact") !== alias) {
    address.searchParams.set("artifact", alias);
    history.replaceState(history.state, "", address);
  }
  const kind = layout === "report" ? "paper" : layout;
  const origin = hostOrigin();
  if (origin === null || (told?.alias === alias && told?.kind === kind)) return;
  told = { alias, kind };
  window.parent.postMessage({ type: HOST_MESSAGE, alias, kind }, origin);
}
