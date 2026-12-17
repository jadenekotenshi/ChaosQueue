import streamDeck from "@elgato/streamdeck";
import { Infobar, KillKey, NextKey, PlayKey, PreviousKey } from "./actions.ts";
import { loadSettings } from "./runtime.ts";

streamDeck.actions.registerAction(new PreviousKey());
streamDeck.actions.registerAction(new PlayKey());
streamDeck.actions.registerAction(new NextKey());
streamDeck.actions.registerAction(new KillKey());
streamDeck.actions.registerAction(new Infobar());

await streamDeck.connect();
await loadSettings();
