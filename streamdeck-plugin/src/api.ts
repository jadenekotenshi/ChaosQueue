// Client for ChaosQueue's /deck/* API. Pure: no Stream Deck imports, so it is unit-tested on its own.

export type Song = {
  id: number;
  title: string;
  artist: string;
  by: string;
  tier: string;
  warning: boolean;
  is_link: boolean;
  startable?: boolean;
};

export type DeckState = {
  ok: boolean;
  show: { name: string; state: string; paid_only: boolean; payments_enabled: boolean; free_full: boolean };
  now: Song | null;
  next: Song | null;
  waiting: number;
  counts: { paid: number; free: number; moderation: number };
  can_next: boolean;
  can_previous: boolean;
  can_play: boolean;
  needs_console: "next" | "play" | null;
  video: { ready: boolean; killed: boolean };
  alert: { tier: string; tier_label: string; by: string; title: string } | null;
};

export type ActionResult = {
  ok: boolean;
  code: string;
  message: string;
  state: DeckState | null;
  url?: string;
};

export type DeckSettings = { baseUrl?: string; token?: string };

export type ErrorKind = "config" | "offline" | "auth" | "refused" | "off" | "busy" | "server";

export class DeckError extends Error {
  kind: ErrorKind;
  short: string; // fits on the infobar
  constructor(kind: ErrorKind, message: string, short: string) {
    super(message);
    this.name = "DeckError";
    this.kind = kind;
    this.short = short;
  }
}

export const DEFAULT_BASE = "http://127.0.0.1:8000";
const LOOPBACK = new Set(["localhost", "127.0.0.1", "[::1]"]);
const MIN_TOKEN = 24;

/** The server address, reduced to scheme://host[:port]. Plain http is only accepted for this computer, so the token
 *  is never sent unencrypted across a network. */
export function normalizeBase(raw?: string): string {
  const text = (raw ?? "").trim() || DEFAULT_BASE;
  let u: URL;
  try {
    u = new URL(text);
  } catch {
    throw new DeckError("config", "The server address is not a valid web address.", "Fix the server address");
  }
  if (u.protocol !== "http:" && u.protocol !== "https:") {
    throw new DeckError("config", "The server address must start with http:// or https://.", "Fix the server address");
  }
  if (u.username || u.password) {
    throw new DeckError("config", "Do not put a user name or password in the server address.", "Fix the server address");
  }
  if (u.protocol === "http:" && !LOOPBACK.has(u.hostname)) {
    throw new DeckError(
      "config",
      "Plain http:// is only allowed for this computer (127.0.0.1). Use https:// for any other address.",
      "Use https or 127.0.0.1",
    );
  }
  return `${u.protocol}//${u.host}`;
}

function fromStatus(status: number): DeckError {
  if (status === 401) return new DeckError("auth", "The server rejected the token.", "Token rejected");
  if (status === 403)
    return new DeckError("refused", "The server refused the request. It must not come through Cloudflare.", "Request refused");
  if (status === 404)
    return new DeckError("off", "The Stream Deck API is switched off on the server (no DECK_API_TOKEN set).", "API off on server");
  if (status === 429) return new DeckError("busy", "Too many wrong tokens. Wait a few minutes.", "Too many tries");
  return new DeckError("server", `The server answered with status ${status}.`, "Server error");
}

function isState(s: unknown): s is DeckState {
  return typeof s === "object" && s !== null && "show" in s && "counts" in s && "video" in s;
}

function text(v: unknown): string {
  return typeof v === "string" ? v : "";
}

export type DeckClient = {
  state(): Promise<DeckState>;
  next(): Promise<ActionResult>;
  previous(): Promise<ActionResult>;
  kill(): Promise<ActionResult>;
  play(): Promise<ActionResult>;
};

export function createClient(settings: DeckSettings, fetchImpl: typeof fetch = fetch, timeoutMs = 4000): DeckClient {
  const base = normalizeBase(settings.baseUrl);
  const token = (settings.token ?? "").trim();
  if (token.length < MIN_TOKEN) {
    throw new DeckError("config", "Paste the Stream Deck token from the server's .env (DECK_API_TOKEN).", "Set the token");
  }

  async function call(method: "GET" | "POST", path: string): Promise<{ status: number; body: Record<string, unknown> }> {
    let res: Response;
    try {
      res = await fetchImpl(base + path, {
        method,
        headers: { authorization: `Bearer ${token}`, accept: "application/json" },
        redirect: "manual", // never follow a redirect with the token attached
        signal: AbortSignal.timeout(timeoutMs),
      });
    } catch {
      throw new DeckError("offline", "Could not reach the ChaosQueue server.", "Server not reachable");
    }
    if (res.status >= 300 && res.status < 400) throw new DeckError("server", "The server redirected the request.", "Server error");
    let body: Record<string, unknown> = {};
    try {
      const parsed: unknown = await res.json();
      if (typeof parsed === "object" && parsed !== null) body = parsed as Record<string, unknown>;
    } catch {
      if (res.status === 200) throw new DeckError("server", "The server's answer was not understood.", "Server error");
    }
    return { status: res.status, body };
  }

  async function post(path: string): Promise<ActionResult> {
    const { status, body } = await call("POST", path);
    if (status !== 200 && status !== 409) throw fromStatus(status);
    return {
      ok: status === 200 && body.ok === true,
      code: text(body.code),
      message: text(body.message),
      state: isState(body.state) ? body.state : null,
      url: typeof body.url === "string" ? body.url : undefined,
    };
  }

  return {
    async state() {
      const { status, body } = await call("GET", "/deck/state");
      if (status !== 200) throw fromStatus(status);
      if (!isState(body)) throw new DeckError("server", "The server's answer was not understood.", "Server error");
      return body;
    },
    next: () => post("/deck/next"),
    previous: () => post("/deck/previous"),
    kill: () => post("/deck/kill"),
    async play() {
      const r = await post("/deck/play");
      if (r.ok && !/^https?:\/\//i.test(r.url ?? "")) {
        return { ...r, ok: false, code: "bad_link", message: "The song's link is not a web address.", url: undefined };
      }
      return r;
    },
  };
}

export function describeError(e: unknown): string {
  return e instanceof DeckError ? e.short : "Unexpected error";
}
