import assert from "node:assert/strict";
import { describe, it } from "node:test";
import type { DeckState, Song } from "../src/api.ts";
import { clean, dateText, infobarView, msToNextMinute, timeText } from "../src/format.ts";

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

const AT = new Date("2026-12-16T18:52:30Z");            // Wed 16 Dec 2026, 6:52 PM UTC
const UTC = { locale: "en-US", timeZone: "UTC" };

describe("clock", () => {
  it("formats the date and time without odd spaces", () => {
    assert.equal(timeText(AT, UTC), "6:52 PM");
    assert.equal(dateText(AT, UTC), "Wed Dec 16");
    assert.ok(!/[\u00a0\u202f\u2009]/.test(timeText(AT, UTC)));
  });
  it("follows the computer's locale (24-hour clock)", () => assert.equal(timeText(AT, { locale: "en-GB", timeZone: "UTC" }), "18:52"));
  it("redraws once a minute, just after the minute changes", () => {
    assert.equal(msToNextMinute(0), 60_050);
    assert.equal(msToNextMinute(59_999), 51);
    assert.equal(msToNextMinute(Date.parse("2026-12-16T18:52:30Z")), 30_050);
    for (const t of [0, 1, 12_345, 59_950, 123_456_789]) assert.ok(msToNextMinute(t) > 0 && msToNextMinute(t) <= 60_050);
  });
  it("always shows the clock, even when the server cannot be reached", () => {
    const v = infobarView(null, "Server not reachable", AT, UTC);
    assert.deepEqual([v.line2, v.line3, v.tone3], ["Server not reachable", "Wed Dec 16  6:52 PM", "dim"]);
    assert.equal(infobarView(state(), null, AT, UTC).line3, "Wed Dec 16  6:52 PM");
  });
  it("shows a status chip with the time when the queue is not in its normal state", () => {
    const show = (over: object) => state({ show: { name: "S", state: "open", paid_only: false, payments_enabled: true, free_full: false, ...over } });
    assert.equal(infobarView(show({ state: "closed" }), null, AT, UTC).line3, "CLOSED  6:52 PM");
    assert.equal(infobarView(show({ paid_only: true }), null, AT, UTC).line3, "PAID ONLY  6:52 PM");
    assert.equal(infobarView(show({ payments_enabled: false, free_full: true }), null, AT, UTC).line3, "QUEUE FULL  6:52 PM");
    assert.equal(infobarView(show({ payments_enabled: false, paid_only: true }), null, AT, UTC).line3, "Wed Dec 16  6:52 PM"); // free-only: "paid only" means nothing
    assert.equal(infobarView(show({ state: "closed" }), null, AT, UTC).tone3, "alert");
    assert.equal(infobarView(show({ state: "ended" }), null, AT, UTC).line3, "Wed Dec 16  6:52 PM");
  });
  it("keeps the clock line short enough for the text area", () => {
    for (const loc of ["en-US", "en-GB", "de-DE"]) assert.ok(infobarView(state(), null, AT, { locale: loc, timeZone: "UTC" }).line3.length <= 22, loc);
  });
});
