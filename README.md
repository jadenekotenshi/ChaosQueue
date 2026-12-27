# ChaosQueue

Music submission queue: submit (link or audio file) → moderation → free / paid queue. Paid options: Skip ($7) and Super Skip ($15, front of paid queue). Export to CSV / XLSX / ODS from `/admin`.

**Play order:** Super Skips (oldest first) → Skips (oldest first) → Free (oldest first).
Payment is taken at submission; moderators can only approve paid items once payment is confirmed. Refused paid items stay in the **Refused and removed** list (administrators) with a one-click refund. Cards and Cash App go through Stripe, PayPal and Venmo go through PayPal; see [PAYPAL_CASHAPP_SETUP.md](docs/PAYPAL_CASHAPP_SETUP.md).

## Local (Docker)
    cp .env.example .env   # set SECRET_KEY and ADMIN_PASSWORD
    docker compose up -d --build   # http://localhost:8000, moderator at /admin
Default `PAYMENT_MODE=mock` shows a fake pay button (refused unless BASE_URL is localhost).

A second show with its own name, artwork and colors runs the same code: see [BRANDING.md](docs/BRANDING.md).

## Production (DigitalOcean)
1. Point a DNS A record at the droplet; open ports 80/443 only (ufw).
2. In `.env`: `BASE_URL=https://your.domain`, `DOMAIN=your.domain`, `PAYMENT_MODE=stripe`, Stripe keys, 32+ char `SECRET_KEY`, 12+ char `ADMIN_PASSWORD`.
3. Stripe dashboard → webhook to `https://your.domain/stripe/webhook`, events `checkout.session.completed` and `checkout.session.async_payment_succeeded`; put its signing secret in `STRIPE_WEBHOOK_SECRET`.
4. `docker compose -f docker-compose.prod.yml up -d --build`
5. Back up the `chaosqueue-data` volume (SQLite DB + uploads).

Use a server with **4 GB of memory**: the malware scanner takes about 1 GB of it, more while it updates. On 2 GB, turn it off (see *Malware scan*).

## Show controls (operator console, `/operator`)
- **Close queue / Open** — temporarily stop (or resume) all new submissions.
- **Paid only** — block free submissions; Skip and Priority Skip stay open.
- **End show** — closes submissions and edits (asks to confirm). Open reopens.
- **Free queue: randomize** — free songs play in random order (**Reshuffle** re-rolls it); off = first come, first served. These two controls are on the **moderator console** (`/admin`), so moderators, operators' accounts that also moderate, and administrators can use them.
- **Next track** — finishes the current song and starts the next. The song playing is never displaced by new arrivals.

## Submitters
Everyone must tick the rights/permissions attestation and agree to `/terms` (version and time recorded with the submission and in exports). After submitting they get a private link (`/s/<token>`) to see status and **edit**; editing sends the song back to moderation (paid skip kept). Moderators can **Send back** with a message instead of rejecting; the submitter fixes it and resubmits without paying again. Reject is final. Paid skips are non-refundable per the terms; the Refund button is discretionary. **The terms text is a draft: have it reviewed.**
- **Google, Apple and Facebook sign-in (optional, submitters only).** Off until you add the keys: see `docs/SOCIAL_LOGIN.md`. Staff accounts always use a password.
- **Social media links.** On My songs a signed-in person can add links to their Facebook, Suno, X, BandLab, Bandcamp, SoundCloud and Instagram pages, plus two others. A named field only accepts an address on that site. The other two refuse shortened links, downloads, redirects, raw IP addresses, imitations of well-known sites, and sites on Cloudflare's malware list (`LINK_REPUTATION=0` skips that lookup). Moderators see them beside the person's songs and administrators on Users & permissions. While the person's song is on air, the operator lite view shows them on stream; they are not on the public queue page. See `app/profile_links.py`.
- **Guests are asked to sign up, without losing their song.** When a guest submits a song, it is checked and saved (with its file), and they are sent to the sign-up page. After signing up or logging in, one button sends it. They can still send it as a guest, change it or discard it. A saved song isn't in the moderation queue and holds no place; unsent ones are deleted after 12 hours. `GUEST_SIGNUP_PROMPT=0` turns this off.
- **Privacy requests.** `/privacy` explains what is kept; administrators erase a person's data (account, songs, files, log entries) from Users & permissions -> *Erase a person's data*. Amounts paid are kept without the name.
- **Accounts (optional for submitters).** Anyone can create a free **submitter** account at `/register` (no administrator needed; closed with `ALLOW_REGISTRATION=0`). A signed-in submitter's songs are tied to the account: **My songs** (`/my`) lists them with their status and a link to edit each one that can still be edited, and a moderator's "send back" request shows there. If email is set up (`SMTP_HOST`; any SMTP service works, including a Gmail account with an app password; administrators can check it with **Send test email** on the Users & permissions page, where they can also see, change, clear and confirm any user's email address) the account's address is confirmed with a one-time link, and **only a confirmed, signed-in submitter is ever emailed** (a link to My songs, with no secret in the mail). Guests can still submit without an account and use their private `/s/<token>` status link, but are never emailed, and a guest's song can't be **sent back** (the moderator console hides the button; reject it with a note, or approve it). A submitter account has no access to any moderator, operator or administrator page, or to Kill Video.
- **Changing a title or artist.** On My songs, a signed-in person can correct the title and artist of their own song while it is waiting for moderation, queued or held. The music, payment, screening result and any warning stay as they are. Because the words show on stream, a song that was already approved needs a moderator's OK again (the card says only the wording changed, and shows the old one), then goes back to its place in the queue without a second skip alert. Songs on air, played, refused or removed can't be changed; sent-back songs use **Fix and resubmit**. Each change is in the audit trail.

## OBS overlay
In OBS add a **Browser Source** with URL `https://your.domain/overlay`, width 1920, height 1080 (the page background is transparent). It polls every 3 s and shows **Now playing** (the head of the queue, until a moderator presses Next track) and **Up next**. Like Nero, it can be split into separate Browser Sources with `?view=`: `queue` (the upcoming song order only, e.g. `/overlay?view=queue&maxItems=3`; the short form `/queueoverlay` is the same thing and takes the same options, e.g. `/queueoverlay?maxItems=10`), `now` (now playing and the flashing-lights warning), `alerts` (only the skip popups), or `all` (the default, everything together). The `queue` and `now` views fill whatever size you give the Browser Source (800x600 fits ten rows); the popup only appears in `alerts` and `all`. Other options: `?count=5` or `?maxItems=5` (0-10 queue rows), `?label=0` (hide the "UP NEXT" heading), `?pos=right`, `?scale=1.25`, `?popup=0`. When a Skip / Priority Skip is approved, a popup announces it for 7 s (slow fade only: no flashing, for photosensitivity). A status chip shows when the queue is closed, paid-only or ended. It is public but only shows title, artist, submitter name and tier of approved songs.

**Three separate 800x600 sources, like Nero** (each short address takes the same options as `/overlay`):

| Source | Address | Shows |
|---|---|---|
| Queue | `/queueoverlay` | upcoming song order |
| Now playing | `/nowoverlay` | the song on now, its flashing-lights warning, and the queue-closed / paid-only / ended chip |
| Alerts | `/alertoverlay` | the Skip / Priority Skip popup (slow fade only), centred in its source; appears when a moderator approves a paid song |

## Queue limits and spam protection
- **One submission per 5 seconds per visitor** (and the existing 6 per 10 minutes). A visitor who submits again too soon sees "Please wait 5 seconds..." with their entries kept; nothing is stored. Change it with `SUBMIT_MIN_INTERVAL_S` (0 = off). This limits submissions per visitor, not total traffic or upload bandwidth: also add a Cloudflare rate-limiting rule on `/submit` (see the Cloudflare guide).
- **Free queue max / Total queue max** (operator console -> *Queue limits*; 0 = unlimited, the default; starting values from `FREE_QUEUE_MAX` and `MAX_QUEUE_LENGTH` in `.env`; a blank field goes back to the `.env` value). "Waiting" means songs awaiting moderation, sent back for edits, or queued; paid songs not yet paid for take no slot.
- **Songs per person** (same form; **administrators** set it, operators see it read-only; 0 = unlimited, the default; starting value `USER_SUBMISSION_MAX`) — the most songs one person may have in a show. A signed-in submitter is counted by account (typing a different YouTube name doesn't help); anyone else by the YouTube username they give, case-insensitively. Rejected and removed songs don't count, so removing a song frees the slot. The next show starts everyone at zero.
- **Free songs per person** (same form and rules; 0 = no limit, the default; starting value `USER_FREE_MAX`) — the most *unpaid* songs one account may send for a show. While it is on, a guest gets one free song per show, by YouTube username. Further free songs are refused straight away; Skip and Priority Skip stay open (unless Songs per person is used up too). The submission page shows how many free songs the person has left. Refused and removed songs give the free song back; a song the hosts moved up to the paid queue still counts; a song held over from an earlier show doesn't.
- **Send-back email** — set `SMTP_HOST` (see `.env.example`); when a song is sent back, its signed-in owner (confirmed email only) is emailed the moderator's request with a link to **My songs**. It is sent in the background, so a mail problem never delays the moderator, and the request is always shown on the submitter's status page and My songs too.
  - **Free queue full:** the queue becomes paid-only by itself and new free submissions get "The free queue is full right now"; Skip and Priority Skip stay open. It reopens on its own as songs play or are rejected. The paid-only button then reads "Free queue full: paid only for now"; clicking it keeps paid-only on until you allow free again.
  - **Total queue full:** every new submission (free and paid) is refused before any payment is taken.
  - The overlay chip reads "FREE QUEUE FULL: PAID ONLY" or "QUEUE FULL". Limits are checked when a submission arrives, so a few simultaneous submissions can slightly overshoot.

### When someone says they "can't submit"
- **Plain http.** Behind Cloudflare, a visitor on `http://` is redirected to the secure address (Cloudflare's own
  **Always Use HTTPS** setting does the same earlier, and is worth turning on). A form sent from any address other than
  `BASE_URL`/`EXTRA_ORIGINS` is refused with an explanation page and a link to the right address, not bare text.
- **Explanations, not dumps.** An incomplete form, an over-size upload and the ten-minute limit each show a normal page
  (the submit form keeps what was typed; a chosen file can't be kept by browsers).
- **Why was it refused?** `docker compose logs app | grep refused` shows one line per refusal with a short reason
  (`closed`, `youtube_name`, `person_limit`, `too_soon`, `rate_limit`, `upload_too_large`, `origin ... is not this site`,
  `sent over plain http`...). Names, emails, titles and links are never logged. The log is cleared when the container
  is recreated.

## Branding
Button/header art lives in `app/static/img/` (supplied pack). `hold` = close queue, `pause` = paid only, `end_show` = end show; `skip` / `priority_skip` are used on the tier cards and overlay popup.

## Security notes
Startup refuses insecure production config. CSRF origin check, login/submit rate limits, CSP and other headers, upload extension + magic-byte checks and size cap, randomised stored filenames, spreadsheet formula-injection neutralised in exports, Stripe webhook signature + amount check, non-root read-only container, app port not public in prod. Uploads are only served to logged-in moderators. Limits: single shared moderator password, in-memory rate limits (single worker).

## Tests
    python3 -m venv .venv && .venv/bin/pip install -r requirements.txt && .venv/bin/pytest


## ChaosShield (photosensitivity screening)

**Off by default.** An administrator turns it on or off with one button on the ChaosShield page (`CHAOSSHIELD=1` in
`.env` makes on the starting value). While it is off, nothing is screened, marked or held back for flashing. Instead,
**moderators watch every uploaded video** (*Watch the video* on the song) and reject any that isn't safe. Approving the song
approves its video, which then shows on stream through the OBS player. A video nobody has reviewed plays as sound only. Kill
Video still hides everything at once. The reviewing must be done by people who are not photosensitive. Links work the same either way
(ChaosShield can't screen them). The malware scan is separate and stays on.

When it is on, video submissions are screened automatically for flashing and pattern hazards before they can be
shown. **Video playback is disabled by default** (`SHIELD_VIDEO_PLAYBACK_ENABLED=0`) until validation
sign-off; screened video plays audio-only. A moderator can watch a blocked video on a separate page, and an
administrator can override its block (OPERATOR_GUIDE). Not a medical device; no guarantee of safety.
See [docs/chaosshield/](docs/chaosshield/): ARCHITECTURE, OPERATOR_GUIDE, INSTALL_APPLE_SILICON,
TROUBLESHOOTING, VALIDATION, KNOWN_LIMITATIONS, ROLLBACK.

## Accounts, shows and hosting
- **Accounts:** moderators, operators and administrators sign in with a username and password (Log in button, top right).
  Moderators moderate submissions and can sign in from anywhere. Operators run the queue (`/operator`: next track,
  open/close, paid-only, order, end/new show) and can also sign in from anywhere (including over Cloudflare), so a
  co-host can take over remotely if something goes wrong; set `OPERATOR_REMOTE_LOGIN=0` to make operators
  local-network-only. Administrators do everything and are always limited to the local network,
  or, for a site hosted on the internet, to devices with their own certificate
  ([CLIENT_CERTIFICATES.md](docs/CLIENT_CERTIFICATES.md)). A remote operator
  moves the queue, the overlays and ChaosShield-controlled playback, but **Play** opens a song's link in the browser
  they are using, not in the window captured on the Mac running OBS. Kill Video is open to every account.
  Submitting needs no account.
- **Payment failed, or they paid another way:** a moderator can press **Approve as free** on a skip that is still waiting for
  payment. It joins the free queue, its unfinished checkout is closed so it can't be charged later, and **To paid** moves it up.
  If the payment turns out to have arrived, nothing changes. It is in the audit trail.
- **Shows:** administrators can start a **New show** (saves the current queue) and recall saved shows.
- **Hosting guides:** [LAN with HTTPS from your own CA](docs/DEPLOY_LAN_HTTPS.md),
  [Cloudflare Tunnel](docs/DEPLOY_CLOUDFLARE_TUNNEL.md).


## Operator console: playing songs
- **Click a queue entry** to put it on air now (the song on air is marked played). **Next track** starts the head of
  the queue; **Previous** returns the song on air to the queue and plays the last played song again.
- **Play** opens the on-air song's link in a **new tab** (capture that tab in OBS, as with Nero). It is only
  available for link songs, and only when an administrator has allowed **manually-vetted links** in the ChaosShield
  panel (off by default). ChaosShield cannot screen links, so that tab is outside its protection: the moderator's
  review and the flashing-lights warning are what protect the operator. Warned songs ask for confirmation first.
- **Play (audio)**: for an uploaded file on air, Play plays its **audio** in the console tab itself (a video plays its
  sound only, never the picture), with a scrubber underneath. It uses the same ChaosShield decision as the OBS player,
  is offered only for the song on air, and the page stops refreshing while a song is playing so it is not cut off.
  Video appears only through the ChaosShield player in OBS, once screening allows it. The OBS player starts approved
  audio by itself, so if it is open too you will hear both.
- **Links to files are screened too.** If a submitted link points straight at an audio or video file (not a web page,
  and never YouTube or other video/music sites), the ChaosShield worker downloads it and from then on it is screened,
  authorized and played like an upload (the moderator row shows "Link check: fetched…"). The fetcher only connects to
  public https addresses on the standard port, checks every redirect, caps size and time, and checks the file's first
  bytes; see `app/linkfetch.py`. Switch it off with `LINK_FETCH=0`.
- **Malware scan:** uploads are checked with ClamAV, which runs beside the app (no file is sent anywhere). An infected
  upload is refused before a submission or payment exists. If the scanner isn't answering, the song is accepted but can't
  be opened, previewed or played until the worker has checked it. An infected file fetched from a link is deleted and its
  song rejected with a note; a paid one can then be refunded as usual. Status and a count are on the ChaosShield page.
  It finds known malware only, and links to other sites are not scanned. To turn it off, set `MALWARE_SCAN=0` in `.env`
  and start the services with `--scale clamav=0`. See `app/malware.py`.
- **Ask for audio file:** on any submitted link a moderator can click **Ask for audio file**. A signed-in submitter gets
  a send-back asking for an MP3, M4A, WAV, FLAC or OGG (a video file also works but must pass screening), by email too
  if they have a confirmed address. A guest has no account to send back to, so the song is rejected with the same
  request as its note, which they see on their status page.
- **Auto-start:** when nothing is on air, the head of the queue takes the now-playing slot by itself (as soon as a
  moderator approves a song, or when the console loads). Next track still moves on as before. A song with a
  flashing-lights warning, or one that has no safe media yet, is never started automatically: it waits for the
  operator. `AUTO_START_QUEUE=0` in `.env` turns auto-start off.

## Terms & conditions (editable)
Administrators edit the wording at **Terms** (`/admin/terms`): the sentence next to the checkbox on the submission and
edit forms, and the full `/terms` page. The built-in default wording is used until a change is saved. Every save is a
new **version** (kept in a history, with who saved it); each submission records the version its submitter agreed to
(it is in the exports as "Terms version"). Someone who had the form open when the terms changed has to read it again
and tick the box again. **Reset** returns to the default wording and keeps the custom one in the history. The text is
always HTML-escaped: `## Heading`, `- list items`, `**bold**`, `[links](https://...)` and `{show_name}` are the only
formatting. Have the wording reviewed by someone qualified.

## Removing a song from the queue
Anyone signed in (moderator, operator, administrator) can **Remove** a queued song, for example when the submitter
asks to be removed: a **Remove** button on each entry of the operator console, and on approved and sent-back songs on
the moderator page (with an optional reason). The slot is freed immediately for someone else. It is not a rejection:
the record is kept with status "removed" and the note (default: "Removed from the queue at the submitter's request"),
the submitter's status page says so, and it appears in the exports. The moderator page lists removals (and
refused songs) in **Refused and removed**, with **Put back for moderation** on each; administrators can refund a paid song there. The song on air and played songs
cannot be removed (use Next track).
**Refused and removed** is one list of every song of the show that was refused or taken out, below ChaosVault on the
moderator console (and at the bottom of the operator console, where songs can be corrected but not put back). Only staff see it: it never appears on the
public queue or to submitters, who see only their own song's status. It can be folded away (▾/▸ beside its heading;
the page remembers how you left it). Administrators also see paid songs refused in earlier shows until they are refunded.
**Putting a refused song back.** **Put back for moderation** works for refused songs as well as removed ones. The song waits
for approval again and its note is cleared. A payment that still stands keeps its skip; if it was refunded, the song comes
back as a free one. A paid song refused in an earlier show joins the current show. A song whose file was deleted by the
malware check needs a new link or file first.
**Edit link or file (moderators, operators and administrators).** Every waiting, approved, sent-back, held, refused or removed song has an
**Edit link or file** fold on the moderator page (and queued and refused songs on the operator console, which never shows
the current link: leave the box empty to keep it), for when someone sent the wrong video. It changes the title and
artist, and the link, or replaces either a link or an upload with a new file (scanned and screened like any upload),
without touching the payment or the tier. Because nobody has checked the new media for flashing lights, the song
goes back to moderation and its old warning is cleared; once approved it returns to the place it had. Correcting only the
title or artist needs no new approval. The song is tagged **edited by staff** on the moderator and operator pages, the
submitter's status page says so, the exports have an "Edited by staff" column naming who did it, and the audit trail records who, when, and the old and new link or file name.
A refused or removed song stays that way after an edit, until it is put back. Songs on air or played can't be edited.
**Shut down public access.** Administrators (on the local network) have a button on the moderator page that cuts off
everything that comes through the Cloudflare tunnel. It asks first (a dialog that spells out what stops, with Cancel
selected); afterwards it turns into a red **PUBLIC ACCESS DISABLED / click to activate CloudFlare tunnel** button that
restores access in one click with no confirmation. While it is off, public visitors get a "Temporarily offline" page,
remote operators are locked out, and Stripe retries its webhooks later. This network, OBS and the Stream Deck keep
working. The app turns the public away by itself; a helper on the host (`deploy/tunnel/`, see
`docs/DEPLOY_CLOUDFLARE_TUNNEL.md`) also stops the tunnel and tells the page whether it did. Both directions are in
the audit trail.
**Moderator page layout.** On a wide screen the moderator console shows two columns by default: the paid and free
queues on the left (Now playing at the top, ChaosVault folded below them), and the moderation queue on the right
(sent-back and held songs, then Refused and removed, folded, below it). The button beside the current show switches
to the single-column list and back; the choice is remembered in that browser. Narrow screens always get the single
column. ChaosVault and Refused and removed start folded in the two-column view and open in the single list, until you
fold or unfold them yourself.
**Filter.** The box above the lists on the moderator page filters every one of them at once (paid, free, ChaosVault,
moderation, sent back, held, refused and removed) by track, artist or submitter (name, YouTube name or email). Capitals
and accents don't matter, and several words must all match. Folded sections with a match open while the filter is on,
queued songs show their real place in the queue, and Now playing always stays visible. The filter lasts through page
refreshes and moderating songs, in that tab only, until you press **Clear filter** or Esc.
A submitter's own status page (`/s/<link>`) updates itself when the song is approved, sent back, played, removed and so
on (and when a payment comes through), so they can leave the tab open. **Administrators** also get **Delete permanently** there: it erases the removed song's
record, ChaosShield results and uploaded file, after a confirmation, and cannot be undone. It is refused for a song
whose payment has not been refunded (refund it first, or keep the record), and it is written to the audit trail.

## YouTube username and first-time flag
The submission form requires a **YouTube username** (the name used in the live chat), so staff can tell who a song
is from. It is shown to moderators and the operator (never on public pages or overlays) and exported as "YouTube
username". A **★ First-time** badge (export column "First-time submitter") marks a submission whose username has
never been seen before: matching ignores case, a leading "@" and extra spaces, looks across all shows, and counts any
earlier submission whatever its outcome, except a paid checkout that was never completed. The username cannot be
changed by the submitter afterwards. Songs submitted before this feature have no username.

## Operator lite view (for a browser window shown on stream)
`/operator/lite` is a stripped-down operator page with only **Previous / Play / Next**, one line saying what is on
air, and the submitter's social media links (or a line saying the song came from a guest; nothing if the account has no links).
`?info=0` hides everything but the buttons. The links are plain text for viewers to read; clicking them does nothing, and
the label typed for an "other" link is left out because nobody has approved it. The page has no names, emails, notes,
YouTube usernames or song links, no navigation and no account name, so it is safe to capture. Play goes through a redirect, so the link's address is never in the page.
It needs the same login, role (operator or administrator) and local network as the operator console, and is never
served through Cloudflare. Sign in once in the browser first, then open the lite view in the window you capture (the
login page itself would show on stream). Songs with a flashing-lights warning still ask for confirmation. For an uploaded
file, Play/Pause plays the song's audio in that window (no picture, no file name).

## Moving a song from a past show into the current show
Open a saved show (**All shows** -> the show) and use **Move to current show** on a song in it. The song keeps its
approval, payment and place within its queue (as a held song does when carried over) and gets the "carried over"
badge; a song that was removed goes back to moderation. Songs that have played, are on air, were rejected, or whose
payment was never completed or was refunded can't be moved, and nothing can be moved into a show that has ended. A moved
paid Skip counts in the current show's end-of-show skip totals from then on. It's a staff action and is in the audit trail.

## Holding a song for a future show
Moderators, operators and administrators can set a song aside for a future show: **Hold for next show** on the
moderator page (pending and approved songs, with an optional note shown to the submitter) and **Next show** on each
queue entry of the operator console. The song leaves tonight's queue immediately (its slot is freed and it disappears
from the public queue and overlays) and appears under "Held for a future show", where **Put back in tonight's queue**
undoes it. When a **new show** is started, every held song moves into it automatically, back in the state it was
held from: approved songs stay approved (and keep their place ahead of songs approved later), paid songs stay paid,
songs held while awaiting moderation return to moderation. Carried songs show a "carried over" badge, the submitter's
page says the song is held, and the exports have a "Carried over from show" column. The song on air, played songs
and unpaid checkouts cannot be held. Only held songs move; everything else stays in the show it was submitted to.

## Skip prices and end-of-show totals
An administrator sets what Skip and Super Skip cost on the operator console (**Prices**, between $1.00 and $500.00;
a Super Skip can't cost less than a Skip). Prices apply to new submissions; songs already submitted keep what they
paid, and blank fields go back to `SKIP_PRICE_CENTS` / `SUPER_SKIP_PRICE_CENTS` in `.env`. When a show is ended the
operator console shows how many Skips and Super Skips were paid for in it (payments taken and not refunded, so the
numbers line up with Stripe, where the dollar amounts live). The Shows page and each show's page list the same totals
for every saved show.

## Login log and audit trail (administrators)
**Login log** (`/admin/logins`): every sign-in attempt with the time, the username typed (cut to 40 characters; never the
password), the address, whether it came through Cloudflare, and why it failed (no such account, wrong password, account
disabled, a local-network account used from outside, or too many attempts). Filter by failures or by username/address.
Kept 180 days, at most 20,000 entries.

**Audit trail** (`/admin/audit`): which signed-in user did what, to which song/user/show, from where, and whether it
went through or was refused. A middleware records every state-changing staff route automatically (approvals, queue
controls, settings, prices, user changes, shows, ChaosShield, password changes, sign-outs), plus exports, uploaded-file
playback and opening a song's link. Passwords are never recorded. Plain page views, public submissions, payments and the
webhook are not staff actions and are not in it. A test fails if a new state-changing route is added without a label in
`app/audit.py`. Kept 365 days, at most 100,000 entries. Both pages are administrator-only and local-network-only.

## Stream Deck (keys and Stream Deck Neo infobar)
A small plugin in `streamdeck-plugin/` gives a Stream Deck **Previous**, **Play** (opens the on-air link in that Mac's
browser), **Next** and **Kill Video** keys, plus a **Now Playing / Up Next** infobar for the Stream Deck Neo
(Stream Deck software 7.6 or newer). It talks to a token-protected API on the server (`/deck/*`, off until
`DECK_API_TOKEN` is set, never available through Cloudflare). A song with a flashing-lights warning is never started
from a key: the key refuses and the infobar says "use console". The infobar is static text, with no scrolling or
flashing. Setup, safety design and troubleshooting: [docs/STREAM_DECK.md](docs/STREAM_DECK.md).

## Moving songs around the queue
Any staff account (moderator, operator or administrator) can move an approved song from the free queue into the paid
queue, for example to give a regular a slot. On the moderator console and the operator console every free-queue row has
a **Position** box and a **To paid** button: type where it should go in the paid queue (1 = next up, empty = the end)
and confirm.

The moderator console also has a **Move** box on every queued song to change its place **within its own queue** (1 =
next up, empty = the end). A Skip can't be put ahead of a Priority Skip, because that is what was paid for, and free
songs can only be placed while the free queue is first-come (in random order they have no fixed place). A hand-placed
position is forgotten if the song leaves the queue (edited, sent back, rejected, removed or held).

**Skipped a song for now?** Pressing Next marks a song played, and it moves to ChaosVault. Every song there (and in the
folded **Played** list on the operator console) has a position box with **Back to free queue** or **Back to paid queue**,
and **To paid** for a free song: type where it should go (1 = next up, empty = the end). It keeps its approval, payment
and flashing-lights warning, there is no second skip alert, and the audit trail records it. The same placing rules
apply: a Skip can't pass a Priority Skip, and a random free queue has no fixed places.

The moderator page refreshes itself: every few seconds it asks the server whether tonight's queue has changed (a song
was approved, moved, played, held or removed, by anyone) and reloads only then. It never reloads while a box has the
cursor or has text typed in it, and a hidden tab catches up when you return. The operator console reloads every 10
seconds on its own.

- **Tier follows the slot:** put ahead of a Priority Skip, the song becomes a Priority Skip (head of the paid queue);
  anywhere else it becomes a Skip. Songs bought later still line up as before: Priority Skips first, then Skips.
- **Nothing is charged or counted:** no payment is recorded, so the song is not in the end-of-show skip totals, and no
  skip popup appears on the alert overlay. The row shows a purple "moved up" badge, the audit trail records who moved
  it and to which position, and exports have a "Moved to paid queue by" column.
- **Only approved free songs in tonight's show,** and not while the show is free-only (there is no paid queue then).
- **It does not stick if the song leaves the queue:** if the song is edited by the submitter, sent back, rejected or
  removed, it becomes a free song again and has to be approved afresh. Holding it for the next show keeps its place.
- There is no "move back to free" button; remove the song and a moderator can put it back for moderation.

## License

MIT. See [LICENSE](LICENSE).
