/**
 * Upstream and prototype links that must keep working (01 section 3, 05
 * section 3.2). nginx sends the classic entry pages to /fv/ with a 302 that
 * keeps the query string, and browsers keep the hash across redirects, so
 * push notification links such as "/#front_door", "/review?id=" and
 * "/explore?event_id=" arrive here with the router pathname relative to
 * /fv.
 */

/** Old path (relative to the router basename) to its new location. */
export const LEGACY_PATHS: Readonly<Record<string, string>> = {
  "/index.html": "/",
  "/explore": "/search",
  "/export": "/exports",
  "/events": "/review",
  "/events/review": "/review",
  "/events/search": "/search",
  "/events/exports": "/exports",
  "/faces": "/library/faces",
  "/classification": "/library/classify",
  "/chat": "/library/chat",
  "/logs": "/system/logs",
  "/replay": "/system/debug",
  "/config": "/settings/yaml",
};

function normalizePath(pathname: string): string {
  const trimmed = pathname.replace(/\/{2,}/g, "/").replace(/(.)\/+$/, "$1");
  return trimmed === "" ? "/" : trimmed;
}

function safeDecode(value: string): string {
  try {
    return decodeURIComponent(value);
  } catch {
    return value;
  }
}

function withQuery(path: string, params: URLSearchParams, hash = ""): string {
  const query = params.toString();
  return `${path}${query ? `?${query}` : ""}${hash}`;
}

/**
 * Resolves an old address to its FalconView location.
 *
 * @param pathname router pathname, for example "/explore"
 * @param search query string including "?", or ""
 * @param hash hash including "#", or ""
 * @param knownCameras cameras the user may open; "/#<camera>" only resolves
 *   for these, any other hash stays where it is
 * @returns the new location (path, query and hash), or null when the
 *   address is already current
 */
export function resolveLegacyRoute(
  pathname: string,
  search: string,
  hash: string,
  knownCameras: readonly string[],
): string | null {
  let path = normalizePath(pathname);
  let query = search.replace(/^\?/, "");
  let fragment = hash;

  // The earlier hash router addresses ("#/review?id=1") become real paths
  if ((path === "/" || path === "/index.html") && hash.startsWith("#/")) {
    const [hashPath, hashQuery = ""] = hash.slice(1).split("?");
    path = normalizePath(hashPath);
    query = hashQuery || query;
    fragment = "";
  }

  const params = new URLSearchParams(query);
  const target = LEGACY_PATHS[path] ?? path;

  // Upstream camera links: "/#front_door" opens that camera
  if (target === "/" && fragment.length > 1) {
    const camera = safeDecode(fragment.slice(1));
    if (knownCameras.includes(camera)) {
      return withQuery(`/live/${encodeURIComponent(camera)}`, params);
    }
  }

  // Upstream "/explore?event_id=" opens one tracked object in search
  if (target === "/search" && params.has("event_id")) {
    const eventId = params.get("event_id") ?? "";
    params.delete("event_id");
    if (!params.has("event")) params.set("event", eventId);
  }

  // An unrecognized hash on an unchanged address resolves to itself
  const next = withQuery(target, params, fragment);
  const current = withQuery(
    normalizePath(pathname),
    new URLSearchParams(search),
    hash,
  );
  return next === current ? null : next;
}

/**
 * Inverse mapping used by "Open in classic UI": the classic page that shows
 * the same thing, relative to window.baseUrl.
 */
export function classicPathFor(pathname: string, search: string): string {
  const path = normalizePath(pathname);
  const params = new URLSearchParams(search.replace(/^\?/, ""));
  const [, area = "", section = ""] = path.split("/");

  switch (area) {
    case "":
      return "";
    case "live":
      return section ? `#${safeDecode(section)}` : "";
    case "review":
      return withQuery("review", params);
    case "search": {
      const event = params.get("event");
      params.delete("event");
      if (event) params.set("event_id", event);
      return withQuery("explore", params);
    }
    case "exports":
      return "export";
    case "library":
      return (
        {
          faces: "faces",
          classify: "classification",
          chat: "chat",
        }[section] ?? "faces"
      );
    case "system":
      return { logs: "logs", debug: "replay" }[section] ?? "system";
    case "settings":
      return section === "yaml" ? "config" : "settings";
    case "alerts":
      return "settings";
    default:
      return path.replace(/^\/+/, "");
  }
}
