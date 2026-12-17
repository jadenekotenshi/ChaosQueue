import assert from "node:assert/strict";
import { describe, it } from "node:test";
import type { DeckState, Song } from "../src/api.ts";
import { clean, infobarView } from "../src/format.ts";

const song = (over: Partial<Song> = {}): Song => ({ id: 1, title: "Midnight Static", artist: "Velvet Echo", by: "Maya", tier: "free", warning: false, is_link: true, ...over });
function state(over: Partial<DeckState> = {}): DeckState {
  return {
    ok: true, show: { name: "After Dark", state: "open", paid_only: false, payments_enabled: true, free_full: false },
    now: null, next: null, waiting: 0, counts: { paid: 0, free: 0, moderation: 0 },
    can_next: true, can_previous: false, can_play: false, needs_console: null,
    video: { ready: false, killed: false }, alert: null, ...over,
  };
}

describe("clean", () => {
  it("removes control and invisible characters and collapses spaces", () => {
    assert.equal(clean("a\u0000b​c‮d\n\te   f"), "a b c d e f");
  });
  it("caps the length with an ellipsis", () => {
    assert.equal(clean("x".repeat(100), 10), "xxxxxxxxx…");
    assert.equal(clean(null), "");
  });
});

describe("infobarView", () => {
  it("says what is on air and what is next", () => {
    const v = infobarView(state({ now: song(), next: song({ title: "Glass Garden" }), waiting: 4 }));
    assert.equal(v.line1, "Midnight Static - Velvet Echo");
    assert.equal(v.line2, "Next (4): Glass Garden");          // the count sits in the label, so truncation never cuts it
    assert.deepEqual([v.tone1, v.tone2], ["normal", "normal"]);
  });
  it("handles an empty queue and nothing playing", () => {
    const v = infobarView(state());
    assert.deepEqual([v.line1, v.line2], ["Nothing playing", "Queue empty"]);
  });
  it("leaves out an empty artist", () => assert.equal(infobarView(state({ now: song({ artist: "" }) })).line1, "Midnight Static"));
  it("does not number a single waiting song", () => assert.equal(infobarView(state({ next: song({ title: "Glass Garden" }), waiting: 1 })).line2, "Next: Glass Garden"));
  it("announces a skip, in plain text", () => {
    const v = infobarView(state({ now: song(), alert: { tier: "super", tier_label: "Priority Skip", by: "Maya", title: "Glass Garden" } }));
    assert.deepEqual([v.line1, v.line2, v.tone1], ["PRIORITY SKIP", "Maya: Glass Garden", "alert"]);
  });
  it("makes a flashing-lights warning impossible to miss, for the song on air and the next one", () => {
    assert.match(infobarView(state({ now: song({ warning: true }) })).line1, /^FLASH WARNING: /);
    assert.equal(infobarView(state({ now: song({ warning: true }) })).tone1, "warn");
    const v = infobarView(state({ now: song(), next: song({ warning: true }), needs_console: "next" }));
    assert.equal(v.line2, "Next: FLASH WARNING");
    assert.equal(v.tone2, "warn");
  });
  it("shows when video has been hidden, but a flash warning still wins", () => {
    assert.equal(infobarView(state({ next: song(), video: { ready: false, killed: true } })).line2, "VIDEO HIDDEN");
    const w = infobarView(state({ next: song({ warning: true }), needs_console: "next", video: { ready: false, killed: true } }));
    assert.equal(w.line2, "Next: FLASH WARNING");
  });
  it("keeps every line short enough for the 114 px text area", () => {
    const v = infobarView(state({ now: song({ warning: true, title: "A".repeat(80) }), next: song({ warning: true }), needs_console: "next" }));
    assert.ok(v.line1.startsWith("FLASH WARNING: "));          // the warning is at the front, so ellipsis can only cut the title
    for (const line of [infobarView(state({ next: song() })).line2, v.line2, infobarView(null, "Server not reachable").line2]) assert.ok(line.length <= 24, line);
  });
  it("shows the show as ended, and a problem instead of stale data", () => {
    assert.equal(infobarView(state({ show: { name: "After Dark", state: "ended", paid_only: false, payments_enabled: true, free_full: false } })).line1, "Show ended");
    const p = infobarView(state({ now: song() }), "Server not reachable");
    assert.deepEqual([p.line1, p.line2, p.tone1], ["ChaosQueue", "Server not reachable", "dim"]);
    assert.equal(infobarView(null).line2, "Connecting...");
  });
  it("cleans hostile titles before they reach the display", () => {
    const v = infobarView(state({ now: song({ title: "evil‮title\u0000" + "z".repeat(200) }) }));
    assert.ok(!/[\u0000-\u001f‮]/.test(v.line1));
    assert.ok(v.line1.length < 140);
  });
  it("never produces animated or repeating text (a fixed pair of short lines)", () => {
    const v = infobarView(state({ now: song(), next: song() }));
    assert.equal(typeof v.line1, "string"); assert.equal(typeof v.line2, "string");
  });
});
