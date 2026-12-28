import type {
  Conversation,
  DecideRequest,
  Harnesses,
  Inbox,
  Loops,
  Message,
  Part,
  SendResponse,
  Session,
  StartRequest,
  StreamEvent,
  Tracing,
  Transcript,
} from "@bright-factory/protocol";
import { SseParser } from "./sse.ts";

export class Unauthorized extends Error {}

export class ApiError extends Error {
  status: number;
  constructor(status: number, detail: string) {
    super(detail);
    this.status = status;
  }
}

export interface StreamOptions {
  after?: number;
  signal: AbortSignal;
  onEvent: (event: StreamEvent) => void;
  onConnected?: (connected: boolean) => void;
  onUnauthorized?: () => void;
}

const SILENCE_MS = 60_000;

/** The registry's chat API (/api/v1). */
export class Api {
  readonly token: string;
  private readonly base: string;

  constructor(token: string, base = "/api/v1") {
    this.token = token;
    this.base = base;
  }

  inbox(archived = false): Promise<Inbox> {
    return this.request("GET", `/inbox${archived ? "?archived=true" : ""}`);
  }

  harnesses(): Promise<Harnesses> {
    return this.request("GET", "/harnesses");
  }

  tracing(): Promise<Tracing> {
    return this.request("GET", "/tracing");
  }

  loops(): Promise<Loops> {
    return this.request("GET", "/loops");
  }

  start(req: StartRequest): Promise<Session> {
    return this.request("POST", "/sessions", req);
  }

  conversation(id: string): Promise<Conversation> {
    return this.request("GET", `/sessions/${id}`);
  }

  transcript(id: string, after = 0): Promise<Transcript> {
    return this.request("GET", `/sessions/${id}/transcript?after=${after}`);
  }

  send(id: string, parts: Part[], questionId?: string): Promise<SendResponse> {
    return this.request("POST", `/sessions/${id}/messages`, {
      parts,
      ...(questionId && { question_id: questionId }),
    });
  }

  /** Attaches a photo to a message, with optional text, as a multipart upload. */
  photo(id: string, file: File, text?: string): Promise<SendResponse> {
    const body = new FormData();
    body.append("file", file, file.name);
    if (text) body.append("text", text);
    return this.call<SendResponse>("POST", `/sessions/${id}/photo`, body);
  }

  /** Fetches a URL that needs the device token (a photo) as an object URL to show. */
  async blob(url: string): Promise<string> {
    const res = await fetch(url, { headers: this.auth() });
    if (res.status === 401) throw new Unauthorized();
    if (!res.ok) throw new ApiError(res.status, res.statusText);
    return URL.createObjectURL(await res.blob());
  }

  decide(id: string, approvalId: string, decision: DecideRequest["decision"]): Promise<Message> {
    return this.request("POST", `/sessions/${id}/approvals/${approvalId}`, { decision });
  }

  read(id: string, seq: number): Promise<void> {
    return this.request("POST", `/sessions/${id}/read`, { seq });
  }

  halt(id: string): Promise<void> {
    return this.request("POST", `/sessions/${id}/halt`);
  }

  archive(id: string, archived: boolean): Promise<void> {
    return this.request(archived ? "POST" : "DELETE", `/sessions/${id}/archive`);
  }

  /** Follows an SSE endpoint until aborted, reconnecting from the last message seq. */
  async stream(path: string, opts: StreamOptions): Promise<void> {
    let after = opts.after ?? 0;
    let backoff = 1000;
    while (!opts.signal.aborted) {
      const attempt = new AbortController();
      const abort = () => attempt.abort();
      opts.signal.addEventListener("abort", abort);
      let watchdog = setTimeout(abort, SILENCE_MS);
      try {
        const url = `${this.base}${path}${path.includes("?") ? "&" : "?"}after=${after}`;
        const res = await fetch(url, {
          headers: { ...this.auth(), Accept: "text/event-stream" },
          signal: attempt.signal,
        });
        if (res.status === 401) {
          opts.onUnauthorized?.();
          return;
        }
        if (!res.ok || !res.body) throw new ApiError(res.status, res.statusText);
        opts.onConnected?.(true);
        backoff = 1000;
        const parser = new SseParser();
        const reader = res.body.pipeThrough(new TextDecoderStream()).getReader();
        while (true) {
          const { value, done } = await reader.read();
          if (done) break;
          clearTimeout(watchdog);
          watchdog = setTimeout(abort, SILENCE_MS);
          for (const e of parser.feed(value)) {
            if (e.id) after = Math.max(after, Number(e.id));
            opts.onEvent(JSON.parse(e.data) as StreamEvent);
          }
        }
      } catch (err) {
        if (opts.signal.aborted) return;
        if (!(err instanceof DOMException || err instanceof TypeError || err instanceof ApiError)) {
          throw err;
        }
      } finally {
        clearTimeout(watchdog);
        opts.signal.removeEventListener("abort", abort);
      }
      opts.onConnected?.(false);
      await sleep(backoff, opts.signal);
      backoff = Math.min(backoff * 2, 15_000);
    }
  }

  private auth(): Record<string, string> {
    return { Authorization: `Bearer ${this.token}` };
  }

  private async request<T>(method: string, path: string, body?: unknown): Promise<T> {
    return this.call<T>(
      method,
      path,
      body === undefined ? undefined : JSON.stringify(body),
      body !== undefined ? { "Content-Type": "application/json" } : {},
    );
  }

  private async call<T>(
    method: string,
    path: string,
    body?: BodyInit,
    headers: Record<string, string> = {},
  ): Promise<T> {
    const res = await fetch(this.base + path, {
      method,
      headers: { ...this.auth(), ...headers },
      body,
    });
    if (res.status === 401) throw new Unauthorized();
    if (!res.ok) {
      const detail = await res.json().then((b) => b.detail, () => res.statusText);
      throw new ApiError(res.status, String(detail));
    }
    return res.status === 204 ? (undefined as T) : res.json();
  }
}

function sleep(ms: number, signal: AbortSignal): Promise<void> {
  return new Promise((resolve) => {
    const t = setTimeout(resolve, ms);
    signal.addEventListener("abort", () => {
      clearTimeout(t);
      resolve();
    }, { once: true });
  });
}
