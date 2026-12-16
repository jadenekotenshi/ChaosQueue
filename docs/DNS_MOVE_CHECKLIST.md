# Moving angelwreck.com's DNS from GoDaddy to Cloudflare

Goal: put `angelwreck.com`'s DNS on Cloudflare so `queue.angelwreck.com` can be served through a Cloudflare
Tunnel, **without losing**:

1. the website forward (`angelwreck.com` and `www` → `https://angelsprague.wixsite.com/angelwreck`), and
2. email (iCloud custom-domain mail) and the other records on the domain.

Only the **nameservers** move. The domain registration stays at GoDaddy and keeps renewing there. Cloudflare's
Free plan covers everything below; the dashboard wording changes from time to time, the ideas don't.

## What is at stake (public lookups, 2026-12-16)

| Name | Type | Value seen | What to do in Cloudflare |
|---|---|---|---|
| `angelwreck.com` | A | `3.33.251.168`, `15.197.225.128` | These are GoDaddy's **forwarding service**. Do **not** keep them. Replace with a proxied placeholder + redirect rule (Step 3). |
| `www.angelwreck.com` | A | same two addresses | Same as above. |
| `angelwreck.com` | MX | `10 mx01.mail.icloud.com` | Copy exactly, **DNS only**. (iCloud normally lists a second MX, `mx02.mail.icloud.com`; I saw only `mx01`, so compare with GoDaddy's page and iCloud's custom-domain settings.) |
| `angelwreck.com` | TXT | `openai-domain-verification=dv-...` | Copy exactly. |
| `_dmarc.angelwreck.com` | TXT | `v=DMARC1; p=reject; ...` | Copy exactly (all of it, including the `rua=` address). |
| NS | | `ns45.domaincontrol.com`, `ns46.domaincontrol.com` | These are what you change in Step 5. Keep a note for rollback. |
| DNSSEC (DS) | | none found | Nothing to turn off. Re-check in the GoDaddy panel. |
| CAA | | none found | Nothing to copy. |
| `queue.angelwreck.com` | | no record | Created later by the tunnel (Step 7). |

**Lookups cannot list every record.** Subdomains, SRV records, extra TXT records (SPF, verification) and
anything else that only shows up if you ask for its exact name are invisible to me. The GoDaddy DNS page is the
source of truth for Step 1.

Observed forward behaviour today: a plain permanent **301** (not a masked/framed page). `http://` and
`https://` on the apex go to the Wix address. `www` goes to the `http://` version of it, and sub-paths such as
`/anything` return 404. The replacement below improves on those two quirks.

## Before you start

- [ ] Pick a quiet time. About an hour hands-on; the nameserver change can take minutes to ~48 hours to be
      seen everywhere. During that window some resolvers answer from GoDaddy and some from Cloudflare, which is
      harmless **as long as both hold the same records** (that's why Steps 1 to 3 come first).
- [ ] Sign in to GoDaddy as the domain owner and to Cloudflare (create the account if needed; turn on 2FA).
- [ ] **Capture GoDaddy's full DNS record list**: use GoDaddy's zone export if it offers one, otherwise
      screenshot or copy every row (type, name, value, TTL). Keep it until the move is a week old.
- [ ] In GoDaddy, note any products on the domain besides forwarding (Website Builder, email, hosting,
      "Domain Forwarding" settings). Anything that relies on GoDaddy's own nameservers will stop working.
- [ ] Confirm DNSSEC is **off** at GoDaddy (a lookup showed no DS record, but check the panel).
- [ ] **Baseline email test:** send a message *to* an address at the domain and one *from* it, and confirm both
      arrive. You'll repeat this after the move.

## Step 1: Add the site to Cloudflare

- [ ] Cloudflare dashboard → **Add a domain** → enter `angelwreck.com` → choose the **Free** plan.
- [ ] Let Cloudflare scan and import the existing records.
- [ ] Cloudflare shows two nameservers for your account (like `xxx.ns.cloudflare.com`). Write them down.
      **Do not change anything at GoDaddy yet.**

## Step 2: Make Cloudflare's records match GoDaddy's

- [ ] Compare every imported record with the GoDaddy list you captured. Add anything missing, in particular
      the MX, the TXT records and `_dmarc` from the table above, plus anything only the GoDaddy page shows.
- [ ] Set **mail and verification records to DNS only** (grey cloud). MX and TXT records can't be proxied
      anyway; any mail-related A/CNAME (for example a `mail.` or `autodiscover.` name) must be grey too.
- [ ] Leave the TTL on Auto.

## Step 3: Replace the GoDaddy forward with a Cloudflare redirect

- [ ] **Delete the imported A records** for `@` and `www` that point at `3.33.251.168` and `15.197.225.128`.
- [ ] Add two **placeholder** records, both **Proxied** (orange cloud):
  - `A` `@` → `192.0.2.1`
  - `A` `www` → `192.0.2.1`

  Nothing is ever sent to that address (it is reserved for documentation). The proxy answers with the redirect
  first, but the records must exist and be proxied for the redirect to fire.
- [ ] **Rules → Redirect Rules → Create rule** (Single Redirect):
  - Filter: *Custom filter expression* →
    ```
    (http.host eq "angelwreck.com") or (http.host eq "www.angelwreck.com")
    ```
  - Action: **Static**, URL `https://angelsprague.wixsite.com/angelwreck`, status **301**, query string **not**
    preserved.
  - **Use exact host matches as above. Do not use a wildcard or "contains angelwreck.com"**, or
    `queue.angelwreck.com` would redirect to the website too.
- [ ] Save and make sure the rule is enabled.

## Step 4: Check before switching

The redirect can't be tested until the zone is active (Cloudflare's edge doesn't serve a pending zone), but the
records can be compared now. Cloudflare's assigned nameservers usually answer for a pending zone; if they
refuse, skip this step.

```bash
NS=xxx.ns.cloudflare.com          # one of the two nameservers from Step 1
dig +short MX angelwreck.com @$NS
dig +short TXT angelwreck.com @$NS
dig +short TXT _dmarc.angelwreck.com @$NS
```

- [ ] These match what GoDaddy's nameservers return:
  ```bash
  dig +short MX angelwreck.com @ns45.domaincontrol.com
  dig +short TXT angelwreck.com @ns45.domaincontrol.com
  dig +short TXT _dmarc.angelwreck.com @ns45.domaincontrol.com
  ```

## Step 5: Switch the nameservers (the actual move)

- [ ] GoDaddy → the domain → **DNS** (or Domain Settings) → **Nameservers** → **Change** → **I'll use my own
      nameservers** → enter the two Cloudflare nameservers → save.
- [ ] **Leave GoDaddy's DNS records and its forwarding setting as they are.** They stop being used but are your
      rollback.
- [ ] Back in Cloudflare, click **Check nameservers** if prompted. Activation can take minutes to a day or two;
      Cloudflare emails you when the site is active.

## Step 6: Verify after activation

```bash
dig +short NS angelwreck.com                       # shows the two Cloudflare nameservers
curl -s -o /dev/null -D - https://angelwreck.com   | grep -i -E '^HTTP|^location'
curl -s -o /dev/null -D - http://angelwreck.com    | grep -i -E '^HTTP|^location'
curl -s -o /dev/null -D - https://www.angelwreck.com | grep -i -E '^HTTP|^location'
dig +short MX angelwreck.com
dig +short TXT angelwreck.com
dig +short TXT _dmarc.angelwreck.com
```

- [ ] All three web requests return `301` with `location: https://angelsprague.wixsite.com/angelwreck`.
- [ ] MX, TXT and `_dmarc` answers are the same as the table above.
- [ ] **Repeat the email test** (to the domain and from it).
- [ ] Open `angelwreck.com` in a browser and confirm it lands on the Wix site.
- [ ] Check anything else that used the domain (other subdomains, verification pages).

If anything is wrong and you can't fix it quickly, **roll back** (below).

## Step 7: Publish queue.angelwreck.com

Only once Step 6 is clean. Follow `docs/DEPLOY_CLOUDFLARE_TUNNEL.md` (the "queue.angelwreck.com, free-only"
section is already set up on mewcat-studio: `BASE_URL`, `PAYMENT_MODE=off`, `MAX_UPLOAD_MB=95`):

- [ ] Zero Trust → Networks → Tunnels → create the tunnel, add the public hostname `queue.angelwreck.com`
      pointing at the app. Cloudflare creates the proxied `queue` DNS record itself (there's none today).
- [ ] You paste the tunnel token into `.env.tunnel` on mewcat-studio yourself.
- [ ] Add the WAF rule blocking `/player`, `/shield/` and `/admin/users` and the rate limit on `/submit` and
      login, **limited to the `queue.angelwreck.com` hostname** so they don't touch the apex redirect.

## Step 8: Clean up (after about a week)

- [ ] Delete the GoDaddy forwarding setting for the domain (its records are already unused).
- [ ] Keep the GoDaddy record capture from the "before you start" step with your notes.

## Rollback

1. GoDaddy → **Nameservers** → **Change** → set them back to `ns45.domaincontrol.com` and
   `ns46.domaincontrol.com`.
2. GoDaddy's untouched records and forwarding resume once resolvers pick the change up (minutes to ~48 hours;
   Cloudflare's copy of the records keeps answering meanwhile, so mail and the redirect keep working).
3. `queue.angelwreck.com` goes offline with it, since that hostname only exists in Cloudflare. The LAN address
   `https://chaosqueue.angel.xebec.ws` is unaffected.

## Things I could not verify

- The complete GoDaddy record list (only public lookups were possible), and whether the second iCloud MX,
  SPF and DKIM records exist. I saw **no SPF and no `sig1._domainkey` record** in public DNS, although
  `_dmarc` is set to `p=reject`. Mail from this domain through iCloud may be rejected by receivers. That
  predates the move, but it is worth checking in iCloud's custom-domain settings.
- Cloudflare's current limit on redirect rules on the Free plan (a single rule is all that's needed here).
- That Cloudflare's assigned nameservers answer for a pending zone (Step 4 says what to do if they don't).
