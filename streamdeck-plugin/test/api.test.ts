import assert from "node:assert/strict";
import { createServer } from "node:http";
import type { IncomingMessage, Server, ServerResponse } from "node:http";
import { after, before, describe, it } from "node:test";
import { createClient, DeckError, normalizeBase } from "../src/api.ts";
import type { DeckState } from "../src/api.ts";

const TOKEN = "t".repeat(32);

function state(over: Partial<DeckState> = {}): DeckState {
  return {
    ok: true,
    show: { name: "Show 1", state: "open", paid_only: false, payments_enabled: true, free_full: false },
    now: null, next: null, waiting: 0, counts: { paid: 0, free: 0, moderation: 0 },
    can_next: false, can_previous: false, can_play: false, needs_console: null,
    video: { ready: false, killed: false }, alert: null, ...over,
  };
}

describe("normalizeBase", () => {
  it("defaults to this computer", () => assert.equal(normalizeBase(""), "http://127.0.0.1:8000"));
  it("keeps only scheme and host", () => assert.equal(normalizeBase("https://q.example.com/some/path?x=1#y"), "https://q.example.com"));
  it("allows plain http only for this computer", () => {
    for (const ok of ["http://127.0.0.1:8000", "http://localhost:8000", "http://[::1]:8000"]) assert.doesNotThrow(() => normalizeBase(ok));
    for (const bad of ["http://192.168.1.5:8000", "http://queue.example.com", "http://127.0.0.1.evil.com"]) {
      assert.throws(() => normalizeBase(bad), (e: unknown) => e instanceof DeckError && e.kind === "config", bad);
    }
  });
  it("refuses other schemes, credentials in the address, and nonsense", () => {
    for (const bad of ["ftp://x.example.com", "javascript:alert(1)", "https://user:pw@x.example.com", "not a url", "file:///etc/passwd"]) {
      assert.throws(() => normalizeBase(bad), DeckError, bad);
    }
  });
});

describe("createClient", () => {
  it("needs a real-looking token", () => {
    for (const t of [undefined, "", "short", " ".repeat(40)]) assert.throws(() => createClient({ token: t }), (e: unknown) => e instanceof DeckError && e.kind === "config");
  });
  it("does not accept a weak address either", () => {
    assert.throws(() => createClient({ baseUrl: "http://10.0.0.5:8000", token: TOKEN }), DeckError);
  });
});

describe("client against a server", () => {
  let server: Server;
  let base = "";
  const seen: { method?: string; url?: string; auth?: string }[] = [];
  let mode = "ok";

  before(async () => {
    server = createServer((req: IncomingMessage, res: ServerResponse) => {
      seen.push({ method: req.method, url: req.url, auth: req.headers.authorization });
      const send = (status: number, body: unknown, headers: Record<string, string> = {}) => {
        res.writeHead(status, { "content-type": "application/json", ...headers });
        res.end(typeof body === "string" ? body : JSON.stringify(body));
      };
      if (mode === "401") return send(401, { detail: "no" });
      if (mode === "403") return send(403, {});
      if (mode === "404") return send(404, {});
      if (mode === "429") return send(429, {});
      if (mode === "500") return send(500, "oops");
      if (mode === "redirect") return send(303, {}, { location: "http://127.0.0.1:1/steal" });
      if (mode === "garbage") return send(200, "not json at all");
      if (req.url === "/deck/state") return send(200, state({ waiting: 3 }));
      if (req.url === "/deck/next") return send(200, { ok: true, code: "ok", message: "Next track.", state: state({ waiting: 2 }) });
      if (req.url === "/deck/previous") return send(409, { ok: false, code: "nothing_before", message: "None.", state: state() });
      if (req.url === "/deck/kill") return send(200, { ok: true, code: "ok", message: "Video hidden.", state: state() });
      if (req.url === "/deck/play") {
        return send(200, { ok: true, code: "ok", message: "Link ready.", url: mode === "badurl" ? "javascript:alert(1)" : "https://example.com/v?1", state: state() });
      }
      return send(404, {});
    });
    await new Promise<void>((r) => server.listen(0, "127.0.0.1", r));
    base = `http://127.0.0.1:${(server.address() as { port: number }).port}`;
  });
  after(() => server.close());

  const client = () => createClient({ baseUrl: base, token: TOKEN });

  it("sends the token as a bearer header, GET for state and POST for actions", async () => {
    mode = "ok"; seen.length = 0;
    assert.equal((await client().state()).waiting, 3);
    await client().next();
    assert.deepEqual(seen.map((s) => [s.method, s.url]), [["GET", "/deck/state"], ["POST", "/deck/next"]]);
    assert.ok(seen.every((s) => s.auth === `Bearer ${TOKEN}`));
  });
  it("returns the fresh state with an action's answer", async () => {
    mode = "ok";
    const r = await client().next();
    assert.ok(r.ok && r.code === "ok" && r.state?.waiting === 2);
  });
  it("treats a refusal (409) as a normal answer, not an exception", async () => {
    mode = "ok";
    const r = await client().previous();
    assert.equal(r.ok, false); assert.equal(r.code, "nothing_before"); assert.ok(r.state);
  });
  it("kill works", async () => assert.ok((await client().kill()).ok));
  it("play hands back the link only if it is a web address", async () => {
    mode = "ok";
    assert.equal((await client().play()).url, "https://example.com/v?1");
    mode = "badurl";
    const bad = await client().play();
    assert.equal(bad.ok, false); assert.equal(bad.url, undefined); assert.equal(bad.code, "bad_link");
  });
  it("maps statuses to clear errors", async () => {
    for (const [m, kind] of [["401", "auth"], ["403", "refused"], ["404", "off"], ["429", "busy"], ["500", "server"]] as const) {
      mode = m;
      await assert.rejects(client().state(), (e: unknown) => e instanceof DeckError && e.kind === kind, m);
      await assert.rejects(client().next(), (e: unknown) => e instanceof DeckError && e.kind === kind, m);
    }
  });
  it("never follows a redirect with the token attached", async () => {
    mode = "redirect"; seen.length = 0;
    await assert.rejects(client().state(), (e: unknown) => e instanceof DeckError && e.kind === "server");
    assert.equal(seen.length, 1);
  });
  it("rejects an answer that is not the expected JSON", async () => {
    mode = "garbage";
    await assert.rejects(client().state(), (e: unknown) => e instanceof DeckError && e.kind === "server");
  });
  it("reports an unreachable server as offline, and a slow one too", async () => {
    await assert.rejects(createClient({ baseUrl: "http://127.0.0.1:1", token: TOKEN }).state(), (e: unknown) => e instanceof DeckError && e.kind === "offline");
    const slow: typeof fetch = (_u, init) => new Promise((_r, rej) => init?.signal?.addEventListener("abort", () => rej(new Error("aborted"))));
    await assert.rejects(createClient({ baseUrl: base, token: TOKEN }, slow, 50).state(), (e: unknown) => e instanceof DeckError && e.kind === "offline");
  });
});
