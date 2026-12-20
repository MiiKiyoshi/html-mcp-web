// The address and the host's frame follow the artifact shown. Once the reader switches, or when
// it named one, the address keeps ?artifact= for the artifact on screen, so a reload or a copied
// link opens it again; only that parameter changes, the others staying as they were. Inside a
// frame, the page tells its host each artifact it shows, on load and on every switch, with a
// message { type: "html-mcp-artifact", alias, kind } posted to the host's own origin alone, read
// from location.ancestorOrigins or, where a browser has none, the referrer's origin (labdeck's
// frame sends its origin as the referrer). kind is "document", "slides" or "paper".
//
// Any page can frame the port, so only a host on this machine is told: a loopback origin,
// localhost, a name under .localhost (labdeck's relay serves its tools there), 127.0.0.1 or
// [::1], or an origin the config names in frame_hosts, as a tunnel's address. Another host, or
// one whose origin cannot be told, is told nothing. README.md, "Inside another page", documents
// the message.
//
// shownArtifact(alias, layout, switched, hosts) does both: switched when the reader chose the
// artifact, hosts the config's frame_hosts. mayTell(origin, hosts) says whether a host is told.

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

export function mayTell(origin, hosts = []) {
  let host;
  try {
    host = new URL(origin).hostname.toLowerCase();
  } catch {
    return false;
  }
  return host === "localhost" || host.endsWith(".localhost") || host === "127.0.0.1" || host === "[::1]"
    || hosts.map((named) => named.toLowerCase()).includes(origin.toLowerCase());
}

export function shownArtifact(alias, layout, switched = false, hosts = []) {
  const address = new URL(location.href);
  // An address that names no artifact is left so until the reader switches: the page opened at
  // its plain address stays there.
  if ((switched || address.searchParams.has("artifact")) && address.searchParams.get("artifact") !== alias) {
    address.searchParams.set("artifact", alias);
    history.replaceState(history.state, "", address);
  }
  const kind = layout === "report" ? "paper" : layout;
  const origin = hostOrigin();
  if (origin === null || !mayTell(origin, hosts) || (told?.alias === alias && told?.kind === kind)) return;
  told = { alias, kind };
  window.parent.postMessage({ type: HOST_MESSAGE, alias, kind }, origin);
}
