// What the Neo infobar says. Static text only: no scrolling, no flashing, no animation (the operator is photosensitive).
import type { DeckState } from "./api.ts";

export type Tone = "normal" | "alert" | "warn" | "dim";
export type InfobarView = { line1: string; line2: string; line3: string; tone1: Tone; tone2: Tone; tone3: Tone };

/** Submitted titles are untrusted text: drop control characters and keep it short. */
const UNSAFE = new RegExp("[\\u{0}-\\u{1f}\\u{7f}-\\u{9f}\\u{200b}-\\u{200f}\\u{2028}-\\u{202e}\\u{2066}-\\u{2069}]", "gu");

export function clean(s: string | null | undefined, max = 60): string {
  const t = (s ?? "").replace(UNSAFE, " ").replace(/\s+/g, " ").trim();
  return t.length > max ? t.slice(0, max - 1) + "…" : t;
}

const SPACES = new RegExp("[\\u{a0}\\u{202f}\\u{2009}]", "gu"); // locale formats may use no-break / thin spaces

export type ClockOptions = { locale?: string; timeZone?: string };

/** "6:52 PM" in the computer's own locale (so a 24-hour computer shows 18:52). */
export function timeText(d: Date, o: ClockOptions = {}): string {
  return new Intl.DateTimeFormat(o.locale, { hour: "numeric", minute: "2-digit", timeZone: o.timeZone }).format(d).replace(SPACES, " ");
}

/** "Wed Dec 16" */
export function dateText(d: Date, o: ClockOptions = {}): string {
  return new Intl.DateTimeFormat(o.locale, { weekday: "short", month: "short", day: "numeric", timeZone: o.timeZone })
    .format(d).replace(SPACES, " ").replace(",", "");
}

/** Milliseconds until the next whole minute (plus a moment), so the clock redraws once a minute and never flickers. */
export function msToNextMinute(nowMs: number): number {
  return 60_000 - (nowMs % 60_000) + 50;
}

/** The third line: the date and time, or (when the queue is not in its normal state) a status chip and the time. */
function clockLine(state: DeckState | null, d: Date, o: ClockOptions): { text: string; tone: Tone } {
  const time = timeText(d, o);
  let chip = "";
  if (state && state.show.state === "closed") chip = "CLOSED";
  else if (state && state.show.state !== "ended" && state.show.payments_enabled && state.show.paid_only) chip = "PAID ONLY";
  else if (state && state.show.state !== "ended" && !state.show.payments_enabled && state.show.free_full) chip = "QUEUE FULL";
  return chip ? { text: `${chip}  ${time}`, tone: "alert" } : { text: `${dateText(d, o)}  ${time}`, tone: "dim" };
}

function songLine(title: string, artist: string): string {
  const t = clean(title) || "Untitled";
  const a = clean(artist, 40);
  return a ? `${t} - ${a}` : t;
}

// The infobar's text area is only about 114 px wide (the background art takes the rest), so every line is written to
// be short, and anything that must not be missed (a flash warning) comes first, where truncation cannot hide it.
export function infobarView(
  state: DeckState | null,
  problem: string | null = null,
  at: Date = new Date(),
  clock: ClockOptions = {},
): InfobarView {
  const c = clockLine(state, at, clock);     // the clock is always there, even when the server cannot be reached
  const line3 = c.text;
  const tone3 = c.tone;
  if (problem || !state) {
    return { line1: "ChaosQueue", line2: clean(problem ?? "Connecting..."), line3, tone1: "dim", tone2: "dim", tone3 };
  }
  if (state.show.state === "ended") {
    return { line1: "Show ended", line2: clean(state.show.name), line3, tone1: "dim", tone2: "dim", tone3 };
  }
  if (state.alert) {
    const who = clean(state.alert.by, 30) || "Someone";
    const label = clean(state.alert.tier_label, 20).toUpperCase() || "SKIP";
    return { line1: label, line2: `${who}: ${clean(state.alert.title)}`, line3, tone1: "alert", tone2: "normal", tone3 };
  }

  const now = state.now;
  const line1 = now ? `${now.warning ? "FLASH WARNING: " : ""}${songLine(now.title, now.artist)}` : "Nothing playing";
  const tone1: Tone = now?.warning ? "warn" : now ? "normal" : "dim";

  let line2: string;
  let tone2: Tone = "normal";
  if (state.needs_console === "next" && state.next) {
    line2 = "Next: FLASH WARNING";
    tone2 = "warn";
  } else if (state.needs_console === "play") {
    line2 = "Link: use console";
    tone2 = "warn";
  } else if (state.video.killed) {
    line2 = "VIDEO HIDDEN";
    tone2 = "warn";
  } else if (state.next) {
    const label = state.waiting > 1 ? `Next (${state.waiting}): ` : "Next: ";
    line2 = `${label}${clean(state.next.title)}`;
  } else {
    line2 = "Queue empty";
    tone2 = "dim";
  }
  return { line1, line2, line3, tone1, tone2, tone3 };
}
