// What the Neo infobar says. Static text only: no scrolling, no flashing, no animation (the operator is photosensitive).
import type { DeckState } from "./api.ts";

export type Tone = "normal" | "alert" | "warn" | "dim";
export type InfobarView = { line1: string; line2: string; tone1: Tone; tone2: Tone };

/** Submitted titles are untrusted text: drop control characters and keep it short. */
const UNSAFE = new RegExp("[\\u{0}-\\u{1f}\\u{7f}-\\u{9f}\\u{200b}-\\u{200f}\\u{2028}-\\u{202e}\\u{2066}-\\u{2069}]", "gu");

export function clean(s: string | null | undefined, max = 60): string {
  const t = (s ?? "").replace(UNSAFE, " ").replace(/\s+/g, " ").trim();
  return t.length > max ? t.slice(0, max - 1) + "…" : t;
}

function songLine(title: string, artist: string): string {
  const t = clean(title) || "Untitled";
  const a = clean(artist, 40);
  return a ? `${t} - ${a}` : t;
}

// The infobar's text area is only about 114 px wide (the background art takes the rest), so every line is written to
// be short, and anything that must not be missed (a flash warning) comes first, where truncation cannot hide it.
export function infobarView(state: DeckState | null, problem: string | null = null): InfobarView {
  if (problem || !state) {
    return { line1: "ChaosQueue", line2: clean(problem ?? "Connecting..."), tone1: "dim", tone2: "dim" };
  }
  if (state.show.state === "ended") {
    return { line1: "Show ended", line2: clean(state.show.name), tone1: "dim", tone2: "dim" };
  }
  if (state.alert) {
    const who = clean(state.alert.by, 30) || "Someone";
    const label = clean(state.alert.tier_label, 20).toUpperCase() || "SKIP";
    return { line1: label, line2: `${who}: ${clean(state.alert.title)}`, tone1: "alert", tone2: "normal" };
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
  return { line1, line2, tone1, tone2 };
}
