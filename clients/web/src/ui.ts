import MarkdownIt from "markdown-it";

export function ago(iso: string, now = Date.now()): string {
  const s = (now - Date.parse(iso)) / 1000;
  if (s < 60) return "just now";
  if (s < 3600) return `${Math.floor(s / 60)}m ago`;
  if (s < 86400) return `${Math.floor(s / 3600)}h ago`;
  return new Date(iso).toLocaleDateString();
}

export function shortId(id: string): string {
  return id.slice(0, 8);
}

export function host(url: string): string {
  try {
    return new URL(url, location.href).host;
  } catch {
    return url;
  }
}

const URL_RE = /https?:\/\/[^\s<>"')\]]+/g;

/** Splits text into plain runs and URLs, for rendering URLs as links. */
export function linkify(text: string): { text: string; url?: string }[] {
  const out: { text: string; url?: string }[] = [];
  let last = 0;
  for (const m of text.matchAll(URL_RE)) {
    if (m.index > last) out.push({ text: text.slice(last, m.index) });
    out.push({ text: m[0], url: m[0] });
    last = m.index + m[0].length;
  }
  if (last < text.length) out.push({ text: text.slice(last) });
  return out;
}

const md = new MarkdownIt({ linkify: true, breaks: true });
md.renderer.rules.link_open = (tokens, i, options, _env, self) => {
  const href = tokens[i].attrGet("href") ?? "";
  if (!href.startsWith("/")) {
    tokens[i].attrSet("target", "_blank");
    tokens[i].attrSet("rel", "noopener noreferrer");
  }
  return self.renderToken(tokens, i, options);
};

/** Renders agent markdown to HTML. Raw HTML in the source is escaped. */
export function markdown(text: string): string {
  return md.render(text);
}
