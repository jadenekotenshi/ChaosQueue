// Shared state for every action: the saved settings, the API client built from them, and the one poller.
import streamDeck from "@elgato/streamdeck";
import { createClient, DeckError, describeError, normalizeBase } from "./api.ts";
import type { DeckClient, DeckSettings, DeckState } from "./api.ts";
import { Poller } from "./poller.ts";

let client: DeckClient | null = null;
let configProblem: DeckError | null = null;

export const poller = new Poller(async (): Promise<DeckState> => currentClient().state());

export function currentClient(): DeckClient {
  if (client) return client;
  throw configProblem ?? new DeckError("config", "Open the plugin settings and enter the token.", "Set the token");
}

export function applySettings(s: DeckSettings): void {
  try {
    client = createClient(s);
    configProblem = null;
  } catch (e) {
    client = null;
    configProblem = e instanceof DeckError ? e : new DeckError("config", "Settings could not be used.", "Check the settings");
  }
  void poller.refresh();
}

async function saved(): Promise<DeckSettings> {
  const g = await streamDeck.settings.getGlobalSettings<{ baseUrl?: string; token?: string }>();
  return { baseUrl: typeof g.baseUrl === "string" ? g.baseUrl : undefined, token: typeof g.token === "string" ? g.token : undefined };
}

export async function loadSettings(): Promise<void> {
  applySettings(await saved());
}

type PiMessage = { event?: string; baseUrl?: unknown; token?: unknown };

/** Messages from the settings page. The saved token is never sent back to it. */
export async function handleSettingsMessage(payload: unknown): Promise<void> {
  const msg = (typeof payload === "object" && payload !== null ? payload : {}) as PiMessage;
  const cur = await saved();
  const send = (p: Record<string, unknown>) => streamDeck.ui.sendToPropertyInspector(p as never);

  if (msg.event === "load") {
    await send({ event: "settings", baseUrl: cur.baseUrl ?? "", tokenSet: !!cur.token });
    return;
  }
  if (msg.event !== "save" && msg.event !== "test") return;

  const baseUrl = typeof msg.baseUrl === "string" ? msg.baseUrl.trim() : cur.baseUrl;
  const token = typeof msg.token === "string" && msg.token.trim() ? msg.token.trim() : cur.token; // blank keeps the saved token
  try {
    normalizeBase(baseUrl);
    const probe = createClient({ baseUrl, token });
    if (msg.event === "save") {
      await streamDeck.settings.setGlobalSettings({ baseUrl: baseUrl ?? "", token: token ?? "" });
      applySettings({ baseUrl, token });
      await send({ event: "saved", ok: true, message: "Saved." });
      return;
    }
    const st = await probe.state();
    await send({
      event: "tested",
      ok: true,
      message: `Connected. Show: ${st.show.name}. ${st.waiting} song(s) waiting${st.now ? ", one on air" : ""}.`,
    });
  } catch (e) {
    const message = e instanceof DeckError ? e.message : "Something went wrong.";
    streamDeck.logger.warn(`settings ${msg.event} failed: ${describeError(e)}`); // never log the token
    await send({ event: msg.event === "save" ? "saved" : "tested", ok: false, message });
  }
}
