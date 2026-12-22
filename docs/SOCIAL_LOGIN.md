# Sign in with Google, Apple or Facebook

Optional, and for **submitters only**. Each service is independent: its button appears on the log in and sign-up pages
once all of its values are in `.env` and the app has been recreated (`up -d --build`, not `restart`). With none set,
nothing changes. Replace `queue.example.org` below with the host in your `BASE_URL`.

## How it behaves
- **Staff keep their passwords.** Moderator, operator and administrator accounts can't sign in this way, so a hijacked
  Google or Facebook account can't reach a staff page. If you promote a submitter who has no password, set one for them
  on Users & permissions.
- **First sign-in** creates a submitter account, or joins an existing submitter account when both the service and we have
  confirmed the same address. Facebook doesn't say whether an address is confirmed, so it always makes a new account,
  and we send our own confirmation link.
- **Existing users** should log in with their password and use **Connect** under My songs, so their songs stay together.
- People without a password can set one under My songs -> Change password. The last way in can't be disconnected.
- `ALLOW_REGISTRATION=0` stops new accounts; connected people can still sign in.
- We store the service's id for the person, a username made from their name, and their email. No tokens are kept.
- Users & permissions shows who uses what, and the login log records these sign-ins.

All three services want the address of a **privacy policy**: use `https://queue.example.org/privacy`. Facebook also wants
**data deletion instructions**: use `https://queue.example.org/privacy#delete`. The page (`app/templates/privacy.html`)
describes what ChaosQueue itself does; read it through and make sure it is true for you. It shows `PRIVACY_CONTACT` (or
the site's sending address) for deletion requests, which someone has to answer. The menus below move around; go by the names of the settings.

## Google (free)
1. <https://console.cloud.google.com/> -> new project -> **Google Auth Platform** (OAuth consent screen): audience
   **External**, app name, support address, your domain, privacy policy. Scopes: `openid`, `email`, `profile` only.
2. **Clients** -> create -> **Web application**. Authorised redirect URI, exactly:
   `https://queue.example.org/auth/google/callback`
3. **Publish** the app. While it is in "Testing", only the test users you list can sign in.
4. `.env`: `GOOGLE_CLIENT_ID=` and `GOOGLE_CLIENT_SECRET=`

Google refuses to sign people in inside some apps' built-in browsers; they need to open the page in Safari or Chrome.

## Facebook (free)
1. <https://developers.facebook.com/> -> create an app with the **Facebook Login** use case (web).
2. Facebook Login settings -> **Valid OAuth redirect URIs**: `https://queue.example.org/auth/facebook/callback`
3. App settings -> Basic: app domain, privacy policy URL, data deletion instructions URL, icon and category.
4. Permissions: `public_profile` and `email`. Switch the app to **Live**; until then only people with a role on the app
   can sign in. Facebook may ask for further checks before it goes live.
5. `.env`: `FACEBOOK_APP_ID=` and `FACEBOOK_APP_SECRET=`

## Apple (needs a paid Apple Developer Program membership)
Skip this section to leave Apple out: with its values empty, the site never mentions it.

1. <https://developer.apple.com/account> -> Identifiers -> an **App ID** with *Sign in with Apple* enabled.
2. Identifiers -> a **Services ID** (for example `org.example.queue.web`), enable *Sign in with Apple*, configure it with
   that App ID, domain `queue.example.org`, and return URL `https://queue.example.org/auth/apple/callback`.
   Apple doesn't accept `localhost` or plain http.
3. Keys -> a new key with *Sign in with Apple*. Download the `.p8` file (possible only once).
4. `.env`: `APPLE_CLIENT_ID=` (the Services ID), `APPLE_TEAM_ID=`, `APPLE_KEY_ID=`, and `APPLE_PRIVATE_KEY=` with the
   file's contents on one line, `\n` between lines. This prints it in that form:
   `awk 'NF{printf "%s\\n",$0}' AuthKey_XXXXXXXXXX.p8`
5. **Hidden addresses:** people may choose "Hide My Email". Apple only forwards our "sent back" emails to them if the
   sending address (`SMTP_FROM`) is registered under Services -> *Sign in with Apple for Email Communication*.

## If something goes wrong
The person sees a short explanation; the app log has the reason (`docker compose logs app | grep -i sign-in`), without
names of failed visitors, tokens or codes. "redirect_uri mismatch" at the service means the address in step 2 differs from
`BASE_URL` + `/auth/<service>/callback`. A half-filled set of values, or an Apple key that can't be read, is reported in
the log at start-up and never stops the app.
