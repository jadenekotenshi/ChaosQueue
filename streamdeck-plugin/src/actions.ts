import streamDeck, { action, SingletonAction } from "@elgato/streamdeck";
import type { KeyDownEvent, SendToPluginEvent, WillAppearEvent, WillDisappearEvent } from "@elgato/streamdeck";
import type { ActionResult, DeckState } from "./api.ts";
import { describeError } from "./api.ts";
import { infobarView, msToNextMinute } from "./format.ts";
import type { Snapshot } from "./poller.ts";
import type { Tone } from "./format.ts";
import { currentClient, handleSettingsMessage, poller } from "./runtime.ts";

const UUID = "com.angelwreck.chaosqueue";

/** One of the four keys. State 0 is the normal picture, state 1 the dimmed one for "not available right now". */
abstract class TransportKey extends SingletonAction {
  #unsubscribe = new Map<string, () => void>();

  /** Should the key look available for this state? */
  abstract available(state: DeckState): boolean;
  abstract run(): Promise<ActionResult>;
  /** Kill Video stays lit even when the server is unreachable, so it never looks disabled. */
  alwaysLit = false;

  onWillAppear(ev: WillAppearEvent): void {
    if (!ev.action.isKey()) return;
    const key = ev.action;
    let shown = -1;
    this.#unsubscribe.set(
      key.id,
      poller.subscribe((snap) => {
        const lit = snap.state ? this.available(snap.state) : this.alwaysLit;
        const want = lit ? 0 : 1;
        if (want !== shown) {
          shown = want;
          void key.setState(want);
        }
      }),
    );
  }

  onWillDisappear(ev: WillDisappearEvent): void {
    this.#unsubscribe.get(ev.action.id)?.();
    this.#unsubscribe.delete(ev.action.id);
  }

  async onKeyDown(ev: KeyDownEvent): Promise<void> {
    try {
      const r = await this.run();
      if (r.state) poller.push(r.state);
      if (!r.ok) await ev.action.showAlert();
    } catch (e) {
      streamDeck.logger.warn(`${ev.action.manifestId} failed: ${describeError(e)}`);
      await ev.action.showAlert();
      void poller.refresh();
    }
  }

  async onSendToPlugin(ev: SendToPluginEvent<never, never>): Promise<void> {
    await handleSettingsMessage(ev.payload);
  }
}

@action({ UUID: `${UUID}.previous` })
export class PreviousKey extends TransportKey {
  available = (s: DeckState) => s.can_previous;
  run = () => currentClient().previous();
}

@action({ UUID: `${UUID}.next` })
export class NextKey extends TransportKey {
  available = (s: DeckState) => s.can_next;
  run = () => currentClient().next();
}

@action({ UUID: `${UUID}.play` })
export class PlayKey extends TransportKey {
  available = (s: DeckState) => s.can_play;
  async run(): Promise<ActionResult> {
    const r = await currentClient().play();
    if (r.ok && r.url) await streamDeck.system.openUrl(r.url); // opens in this Mac's browser, the window OBS captures
    return r;
  }
}

@action({ UUID: `${UUID}.kill` })
export class KillKey extends TransportKey {
  alwaysLit = true;
  available = () => true;
  run = () => currentClient().kill();
}

const COLOURS: Record<Tone, string> = { normal: "#ffffff", alert: "#ffd166", warn: "#ffb454", dim: "#9a95ad" };

/** The Stream Deck Neo infobar: three lines of static text (song, next, clock). */
@action({ UUID: `${UUID}.infobar` })
export class Infobar extends SingletonAction {
  #unsubscribe = new Map<string, () => void>();

  async onWillAppear(ev: WillAppearEvent): Promise<void> {
    if (!ev.action.isNeoInfobar()) return;
    const bar = ev.action;
    await bar.setFeedbackLayout("layouts/infobar.json");
    let shown = "";
    let latest: Snapshot = poller.last;
    const render = (): void => {
      const v = infobarView(latest.state, latest.problem, new Date());
      const feedback = {
        line1: { value: v.line1, color: COLOURS[v.tone1] },
        line2: { value: v.line2, color: COLOURS[v.tone2] },
        line3: { value: v.line3, color: COLOURS[v.tone3] },
      };
      const key = JSON.stringify(feedback);
      if (key !== shown) {
        shown = key;
        void bar.setFeedback(feedback);
      }
    };
    // The clock redraws once, on the minute (never every second), whatever the server is doing.
    let timer: ReturnType<typeof setTimeout> | null = null;
    const tick = (): void => {
      render();
      timer = setTimeout(tick, msToNextMinute(Date.now()));
    };
    const unsubscribe = poller.subscribe((snap) => {
      latest = snap;
      render();
    });
    timer = setTimeout(tick, msToNextMinute(Date.now()));
    this.#unsubscribe.set(bar.id, () => {
      unsubscribe();
      if (timer) clearTimeout(timer);
    });
  }

  onWillDisappear(ev: WillDisappearEvent): void {
    this.#unsubscribe.get(ev.action.id)?.();
    this.#unsubscribe.delete(ev.action.id);
  }

  async onSendToPlugin(ev: SendToPluginEvent<never, never>): Promise<void> {
    await handleSettingsMessage(ev.payload);
  }
}
