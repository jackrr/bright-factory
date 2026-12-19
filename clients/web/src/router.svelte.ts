export type Route = { name: "inbox" } | { name: "loops" } | { name: "session"; id: string };

export function parse(path: string): Route {
  if (/^\/loops\/?$/.test(path)) return { name: "loops" };
  const m = path.match(/^\/sessions\/([^/]+)\/?$/);
  return m ? { name: "session", id: decodeURIComponent(m[1]) } : { name: "inbox" };
}

export const router = $state({ route: parse(location.pathname) });

addEventListener("popstate", () => {
  router.route = parse(location.pathname);
});

export function navigate(path: string): void {
  if (path === location.pathname) return;
  history.pushState(null, "", path);
  router.route = parse(path);
}

/** Click handler for in-app links: plain clicks navigate without a reload. */
export function follow(e: MouseEvent): void {
  if (e.defaultPrevented || e.button !== 0 || e.metaKey || e.ctrlKey || e.shiftKey || e.altKey) {
    return;
  }
  const a = (e.target as Element).closest("a");
  const href = a?.getAttribute("href");
  if (!a || !href?.startsWith("/") || a.target) return;
  e.preventDefault();
  navigate(href);
}
