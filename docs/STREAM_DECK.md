# Stream Deck and Stream Deck Neo

The plugin in `streamdeck-plugin/` puts the queue transport on a Stream Deck:

| Control | What it does |
|---|---|
| **Previous track** key | The song on air goes back to the queue and the last played song goes on air again. |
| **Play (open link)** key | Opens the link of the song on air in **this Mac's** default browser (the window OBS captures). |
| **Next track** key | Puts the next song on air. |
| **Kill Video** key | Hides submitted video at once. Audio keeps playing. |
| **Now playing infobar** (Stream Deck Neo) | Three short lines on the ChaosQueue-branded bar: what is on air, what is up next, and the date and time. |

Keys are dimmed when they cannot be used right now (nothing to go back to, no link on air, show ended, next song has a
warning). Kill Video is never dimmed.

Needs: Stream Deck software **7.6 or newer** (the Neo infobar arrived in 7.6) on macOS 13+. The plugin runs on the Mac
the Stream Deck is plugged into. For this show that is the Mac that runs OBS and the ChaosQueue container.

## Safety design (the operator has photosensitive epilepsy)

- **A key press never skips a warning.** If the song that would start has a flashing-lights warning, **Next**,
  **Previous** and **Play** refuse and change nothing. The infobar says `Next: FLASH WARNING`. The
  operator console asks for confirmation before starting such a song; a key press has no way to ask.
- **The infobar is static text.** No scrolling, no animation, no flashing. A skip shows as plain text for about 20
  seconds (`PRIORITY SKIP` / `Maya: song title`). Titles are cleaned of control characters before display.
- **The clock is the third line** (`Wed Dec 16  6:52 PM`). It redraws once a minute, never every second, and it stays
  on screen when the server cannot be reached. It uses the computer's own locale, so a 24-hour computer shows `18:52`.
  When the queue is not in its normal state the date is replaced by a gold status chip: `CLOSED  6:52 PM`,
  `PAID ONLY  6:52 PM` (including when the free queue is full) or `QUEUE FULL  6:52 PM` (free-only mode).
- **The text area is only about 114 px wide** (the bar's artwork takes the rest), so lines are short and anything that
  must not be missed comes first: a warning reads `FLASH WARNING: title`, so truncation can only cut the title.
- **Kill Video** only ever makes things safer, and works even when the plugin cannot read the queue.
- **Only what the infobar needs leaves the server:** title, artist, submitter's display name, tier, warning flag,
  counts. Never emails, notes, YouTube usernames, moderator notes, or the queue's links. The one link the API returns
  is the song already on air, and only when link playback is switched on in the ChaosShield panel.

## Set it up

### 1. Turn the API on (server)

Make a long random token and put it in the server's `.env`, then restart the app:

```bash
python3 -c "import secrets; print(secrets.token_urlsafe(32))"
```

```
DECK_API_TOKEN=<the token, at least 24 characters>
```

With no `DECK_API_TOKEN` the whole `/deck/*` API answers 404. The app refuses to start if the token is shorter than 24
characters. To read the token later on the server: `grep '^DECK_API_TOKEN=' ~/ChaosQueue/.env`.

### 2. Build and install the plugin

Needs Node.js 20 or newer on the machine you build on (the Stream Deck app brings its own Node to run the plugin).

```bash
cd streamdeck-plugin
npm install
npm test            # unit tests
npm run pack        # writes dist/com.angelwreck.chaosqueue.streamDeckPlugin
```

Double-click `dist/com.angelwreck.chaosqueue.streamDeckPlugin` on the Mac with the Stream Deck and confirm the install.
`npm run validate` runs Elgato's own manifest check. `sh tools/make-art.sh` regenerates the key pictures from the
ChaosQueue button art (needs ImageMagick).

### 3. Add the actions and enter the settings

In the Stream Deck app, open the **ChaosQueue** category and drag the actions onto keys. Drag **Now playing infobar**
onto the Neo's infobar. Click any ChaosQueue key, then in its settings:

- **Server address:** `http://127.0.0.1:8000` when the Stream Deck is on the same Mac as the app (the default).
  Plain `http://` is accepted only for this computer; any other address must be `https://`. An `https://` address
  signed by a private CA will most likely fail the certificate check, because Node does not use the macOS keychain
  by default. Use the 127.0.0.1 address.
- **Stream Deck token:** paste `DECK_API_TOKEN`. Press **Save**, then **Test connection**. The saved token is never
  shown again; leave the box empty to keep it.

The settings are shared by every ChaosQueue key. The token is kept in the Stream Deck app's settings for the plugin
on that Mac (not encrypted), so treat that Mac's account like any other place the token could be read from.

## What the infobar says when something is wrong

| Infobar text | Meaning | Fix |
|---|---|---|
| `Next: FLASH WARNING` / `Link: use console` | A key would have started or opened a song with a flashing-lights warning | Do it from the operator console, which asks you to confirm |
| `VIDEO HIDDEN` | Kill Video is active | Re-arm in the ChaosShield panel |
| `Set the token` / `Fix the server address` | Settings missing or invalid | Open a ChaosQueue key's settings |
| `Server not reachable` | App down, wrong address, or a 4 second timeout | Check the container is running and the address |
| `Token rejected` | Token differs from `DECK_API_TOKEN` | Re-paste it; remember a restart after changing `.env` |
| `API off on server` | `DECK_API_TOKEN` is empty on the server | Set it and restart the app |
| `Request refused` | The request carried Cloudflare headers | Point the plugin at `127.0.0.1`, not the public name |
| `Too many tries` | Many wrong tokens from this address | Wait five minutes, fix the token |

## The API (what the plugin calls)

All calls send `Authorization: Bearer <DECK_API_TOKEN>`. There is no cookie and no CSRF token, so a web page cannot
use it. Anything that carries a Cloudflare header is refused (403) even with the right token. Wrong tokens are rate
limited (20 per 5 minutes per address); the right token is never locked out.

| Call | Result |
|---|---|
| `GET /deck/state` | Show, song on air, next song, counts, `can_next` / `can_previous` / `can_play`, `needs_console`, video state, current skip alert |
| `POST /deck/next` | Starts the next song. `409 needs_console` if it has a warning; `409 ended` after the show |
| `POST /deck/previous` | Goes back one song. `409 nothing_before` / `needs_console` |
| `POST /deck/kill` | Hides submitted video |
| `POST /deck/play` | Returns `{url}` of the song on air; `409 not_a_link` / `needs_console` |

### Read-only token for display-only plugins

A clock or status display should not hold a token that can press Next or Kill Video. Set a second token in the
server's `.env`:

```
DECK_READ_TOKEN=<another long random token, at least 24 characters, different from DECK_API_TOKEN>
```

It is accepted by `GET /deck/state` only. On every other `/deck/*` call it gets `403 This token is read-only` and
nothing happens. It is also refused through Cloudflare, and the full token still works everywhere. If only
`DECK_READ_TOKEN` is set, the state is available and the action calls stay off (404). State reads are not recorded in
the audit trail, whichever token is used.

Every action answers with the fresh `state`. Each call that changes something is recorded in the audit trail as
`(Stream Deck)`; plain state reads are not. To rotate the token, change `DECK_API_TOKEN`, restart the app, and paste the
new one into the plugin settings.

## Limits

- **Not yet run on real hardware.** The manifest, layout and images pass Elgato's validator, the client and display
  logic have unit tests, and the API was exercised end to end against a real instance. Nobody has yet pressed a key on
  an actual Stream Deck Neo, so the infobar's look (font size, truncation) may need small adjustments.
- Long titles are cut off with "..." rather than scrolled (deliberately: no motion on the infobar).
- The infobar's text is small (12, 10 and 9 px) because three lines share a band about 34 px tall. The sizes are in
  `streamdeck-plugin/com.angelwreck.chaosqueue.sdPlugin/layouts/infobar.json` if they need adjusting on the real device.
- The date and time format follows the computer's locale; there is no setting for it yet. Time zone is the computer's.
- **Play** opens the default browser; it does not move or focus the captured window.
- The key pictures are the ChaosQueue button art. **Kill Video** is a static icon drawn for this plugin.
