import assert from "node:assert/strict";
import { describe, it } from "node:test";
import { DeckError } from "../src/api.ts";
import type { DeckState } from "../src/api.ts";
import { Poller } from "../src/poller.ts";
import type { Snapshot } from "../src/poller.ts";

const st = (waiting: number): DeckState => ({
  ok: true, show: { name: "S", state: "open", paid_only: false, payments_enabled: true, free_full: false },
  now: null, next: null, waiting, counts: { paid: 0, free: 0, moderation: 0 }, can_next: false, can_previous: false, can_play: false,
  needs_console: null, video: { ready: false, killed: false }, alert: null,
});
const wait = (ms: number) => new Promise((r) => setTimeout(r, ms));

describe("Poller", () => {
  it("starts with the first subscriber, shares one poll, and stops with the last", async () => {
    let calls = 0;
    const p = new Poller(async () => st(++calls), 20, 20);
    const a: Snapshot[] = [], b: Snapshot[] = [];
    const ua = p.subscribe((s) => a.push(s));
    const ub = p.subscribe((s) => b.push(s));
    assert.ok(p.running);
    await wait(90);
    assert.ok(calls >= 3 && calls <= 8, `calls=${calls}`);                 // one shared loop, not one per subscriber
    assert.equal(a.at(-1)?.state?.waiting, b.at(-1)?.state?.waiting);
    ua();
    assert.ok(p.running);
    ub();
    assert.equal(p.running, false);
    const after = calls;
    await wait(60);
    assert.ok(calls <= after + 1);                                          // stopped (at most one in flight)
  });

  it("turns a failure into a short problem, then recovers", async () => {
    let fail = true;
    const p = new Poller(async () => { if (fail) throw new DeckError("offline", "long text", "Server not reachable"); return st(1); }, 15, 15);
    const seen: Snapshot[] = [];
    const un = p.subscribe((s) => seen.push(s));
    await wait(50);
    const now = (): Snapshot => p.last;                                      // (re-read: the value changes while we wait)
    assert.equal(now().problem, "Server not reachable"); assert.equal(now().state, null);
    fail = false;
    await wait(60);
    assert.equal(now().problem, null); assert.equal(now().state?.waiting, 1);
    un();
  });

  it("does not overlap polls when the server is slow", async () => {
    let inFlight = 0, maxInFlight = 0;
    const p = new Poller(async () => { inFlight++; maxInFlight = Math.max(maxInFlight, inFlight); await wait(40); inFlight--; return st(0); }, 5, 5);
    const un = p.subscribe(() => {});
    for (let i = 0; i < 5; i++) void p.refresh();
    await wait(150);
    un();
    assert.equal(maxInFlight, 1);
  });

  it("push() uses an action's own fresh answer immediately", () => {
    const p = new Poller(async () => st(0), 1000, 1000);
    const seen: Snapshot[] = [];
    p.subscribe((s) => seen.push(s)); p.stop();
    p.push(st(9));
    assert.equal(seen.at(-1)?.state?.waiting, 9);
  });

  it("a throwing listener does not stop the others", () => {
    const p = new Poller(async () => st(0), 1000, 1000);
    let got = 0;
    p.subscribe(() => { throw new Error("boom"); });
    p.subscribe(() => { got++; });
    p.stop();
    p.push(st(1));
    assert.ok(got >= 2);
  });

  it("can swap its source when settings change", async () => {
    const p = new Poller(async () => st(1), 1000, 1000);
    p.setSource(async () => st(7));
    await p.refresh();
    assert.equal(p.last.state?.waiting, 7);
  });
});
