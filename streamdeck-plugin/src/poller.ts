// One shared poll of /deck/state for every key and the infobar. Starts with the first visible action, stops with the last.
import { describeError } from "./api.ts";
import type { DeckState } from "./api.ts";

export type Snapshot = { state: DeckState | null; problem: string | null };
type Listener = (s: Snapshot) => void;

export class Poller {
  last: Snapshot = { state: null, problem: "Connecting..." };
  #source: () => Promise<DeckState>;
  #okMs: number;
  #errMs: number;
  #listeners = new Set<Listener>();
  #running = false;
  #busy = false;
  #timer: ReturnType<typeof setTimeout> | null = null;

  constructor(source: () => Promise<DeckState>, okMs = 2000, errMs = 6000) {
    this.#source = source;
    this.#okMs = okMs;
    this.#errMs = errMs;
  }

  setSource(source: () => Promise<DeckState>): void {
    this.#source = source;
  }

  subscribe(fn: Listener): () => void {
    this.#listeners.add(fn);
    try {
      fn(this.last);
    } catch {
      /* a broken listener must not stop the others (or the action that is appearing) */
    }
    this.start();
    return () => {
      this.#listeners.delete(fn);
      if (this.#listeners.size === 0) this.stop();
    };
  }

  /** Use a state that an action's own reply just delivered (no need to wait for the next poll). */
  push(state: DeckState): void {
    this.#publish({ state, problem: null });
  }

  async refresh(): Promise<void> {
    if (this.#busy) return;
    this.#busy = true;
    try {
      this.#publish({ state: await this.#source(), problem: null });
    } catch (e) {
      this.#publish({ state: null, problem: describeError(e) });
    } finally {
      this.#busy = false;
    }
  }

  start(): void {
    if (this.#running) return;
    this.#running = true;
    void this.refresh().finally(() => this.#schedule());
  }

  stop(): void {
    this.#running = false;
    if (this.#timer) clearTimeout(this.#timer);
    this.#timer = null;
  }

  get running(): boolean {
    return this.#running;
  }

  #schedule(): void {
    if (!this.#running) return;
    this.#timer = setTimeout(() => {
      void this.refresh().finally(() => this.#schedule());
    }, this.last.problem ? this.#errMs : this.#okMs);
  }

  #publish(s: Snapshot): void {
    this.last = s;
    for (const fn of [...this.#listeners]) {
      try {
        fn(s);
      } catch {
        /* a broken listener must not stop the others */
      }
    }
  }
}
