import type { Api } from "./api.ts";
import { textOf } from "./live.ts";
import { storage } from "./storage.ts";

/** Session titles: the first line of each session's first text. */
export const titles = $state<Record<string, string>>({});

const requested = new Set<string>();

export function loadTitle(api: Api, id: string): void {
  if (titles[id] || requested.has(id)) return;
  const cached = storage.get(`bright.title.${id}`);
  if (cached !== null) {
    titles[id] = cached;
    return;
  }
  requested.add(id);
  api.transcript(id).then(
    (tr) => {
      const first = tr.events.map((e) => textOf(e.message.parts)).find(Boolean);
      if (!first) {
        requested.delete(id);
        return;
      }
      const title = first.split("\n")[0].slice(0, 120);
      storage.set(`bright.title.${id}`, title);
      titles[id] = title;
    },
    () => requested.delete(id),
  );
}
