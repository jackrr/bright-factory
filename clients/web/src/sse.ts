export interface SseEvent {
  event: string;
  data: string;
  id?: string;
}

/** Incremental parser for a text/event-stream body. */
export class SseParser {
  private buffer = "";
  private event = "";
  private data: string[] = [];
  private id: string | undefined;

  feed(chunk: string): SseEvent[] {
    let text = this.buffer + chunk;
    // A trailing \r may be the first half of \r\n.
    const held = text.endsWith("\r") ? "\r" : "";
    if (held) text = text.slice(0, -1);
    const lines = text.split(/\r\n|\n|\r/);
    this.buffer = (lines.pop() ?? "") + held;
    const out: SseEvent[] = [];
    for (const line of lines) {
      if (line === "") {
        if (this.data.length) {
          out.push({
            event: this.event || "message",
            data: this.data.join("\n"),
            ...(this.id !== undefined && { id: this.id }),
          });
        }
        this.event = "";
        this.data = [];
        this.id = undefined;
        continue;
      }
      if (line.startsWith(":")) continue;
      const colon = line.indexOf(":");
      const field = colon < 0 ? line : line.slice(0, colon);
      let value = colon < 0 ? "" : line.slice(colon + 1);
      if (value.startsWith(" ")) value = value.slice(1);
      if (field === "event") this.event = value;
      else if (field === "data") this.data.push(value);
      else if (field === "id") this.id = value;
    }
    return out;
  }
}
