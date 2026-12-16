# ChaosQueue on the local network over HTTPS (certificate from your own CA)

Visitors on the LAN browse to `https://chaosqueue.angel.xebec.ws`. A native **Caddy** on the Mac terminates TLS
with a certificate your CA signs and forwards to the app container (published only on `127.0.0.1:8000`).

**Why Caddy runs natively, not in Docker:** Docker Desktop for Mac hides the visitor's real address from
containers. ChaosQueue needs it to enforce "administrators only from the local subnet". Caddy on the Mac sees
the real address and passes it on (`X-Forwarded-For`), and the app trusts it because nothing else can reach
the app's port.

## 1. Name and address
- Give the Mac a **DHCP reservation** on the firewall, and add a DNS override (e.g. Unbound host override on
  pfSense/OPNsense) so `chaosqueue.angel.xebec.ws` resolves to the Mac's LAN address.
- Install the **CA certificate** (`certs/ca.pem`) as trusted on every device that will browse to the site
  (Keychain Access -> System -> Always Trust on macOS; Windows: Trusted Root Certification Authorities;
  phones: install the profile/certificate). Otherwise browsers show a warning.

## 2. Key and CSR (done on this Mac; the private key never leaves it)
```
scripts/make-csr.sh chaosqueue.angel.xebec.ws 172.16.10.138     # hostname, then any extra names/IPs people will use
```
This writes `certs/chaosqueue.angel.xebec.ws.key` (private, mode 600, git-ignored) and
`certs/chaosqueue.angel.xebec.ws.csr`. Send **only the .csr** to the CA. It asks for an ECDSA P-256 server
certificate with Subject Alternative Names, key usage `digitalSignature` and extended key usage `serverAuth`.
(The IP SAN is only needed if people browse by IP; drop it if the address might change.)

On the firewall CA (pfSense/OPNsense: Certificates -> sign a CSR / "Sign Certificate"): choose **server
certificate**, a lifetime of about 1 year, and make sure the **SANs are kept**. Browsers ignore the CN;
without a SAN matching the hostname they reject the certificate.

> **OPNsense ignores the extensions in the CSR.** A CSR that asks for SANs is still signed with none, and the
> certificate comes back marked "OPNsense Generated Server Certificate". Type the names into the signing
> dialog's alternative-names fields yourself (a DNS entry for the hostname, and an IP entry if people browse by
> IP). Then check the result with the commands in step 3: the output must list `Subject Alternative Name`.
> Extra names in a certificate only make TLS valid for them; Caddy still answers only for the hostname in
> `deploy/lan/Caddyfile` (an empty 200 for any other host), and logins elsewhere fail the app's origin check.

## 3. Install the signed certificate
Save the signed certificate as `certs/chaosqueue.angel.xebec.ws.crt` (PEM), then check it before using it:
```
openssl verify -CAfile certs/ca.pem certs/chaosqueue.angel.xebec.ws.crt
openssl x509 -in certs/chaosqueue.angel.xebec.ws.crt -noout -subject -ext subjectAltName,extendedKeyUsage -dates
# the key and certificate must match (the two lines must be identical):
openssl x509 -in certs/chaosqueue.angel.xebec.ws.crt -noout -pubkey | openssl sha256
openssl pkey -in certs/chaosqueue.angel.xebec.ws.key -pubout | openssl sha256
```

## 4. App settings (`.env`)
**Going public on the LAN means real payments:** the app refuses `PAYMENT_MODE=mock` (anyone could mark a
submission paid) unless `BASE_URL` is localhost, so with an https `BASE_URL` you need `PAYMENT_MODE=stripe`,
`STRIPE_SECRET_KEY` and `STRIPE_WEBHOOK_SECRET`.

```
BASE_URL=https://chaosqueue.angel.xebec.ws
ADMIN_ALLOWED_NETS=172.16.10.0/24          # your LAN subnet (administrators may only act from here)
SECRET_KEY=...                             # 32+ random characters
ADMIN_USERNAME=admin
ADMIN_PASSWORD=...                         # 12+ characters; creates the first administrator once
```
Using the Cloudflare Tunnel as well? Add `EXTRA_ORIGINS=https://queue.example.com` (see the tunnel guide).

## 5. Start
```
docker compose up -d --build                       # app on 127.0.0.1:8000
brew install caddy                                 # once
CERT_DIR=$PWD/certs caddy run --config deploy/lan/Caddyfile     # in the foreground, to try it
```
Caddy listens on 443 (and redirects 80 to 443).

**Start automatically (installed on this Mac):** `deploy/lan/install-launchagent.sh` installs a per-user launchd
agent (`com.chaosqueue.caddy`) that starts Caddy when you log in and restarts it if it dies. macOS blocks
background processes from reading `~/Documents`, so the script copies the Caddyfile and the certificate/key to
`~/.chaosqueue-caddy` (mode 700). **Re-run the script after renewing the certificate.** Logs:
`~/Library/Logs/chaosqueue-caddy.log`. Remove it with `deploy/lan/install-launchagent.sh uninstall`.
Because it is a login agent, the Mac must be logged in (enable automatic login or sign in before the show),
the same as Docker Desktop.

## 6. Who can do what
| | Moderator | Operator | Administrator |
|---|---|---|---|
| Sign in from | anywhere (LAN, or the public internet via Cloudflare) | **loopback or `ADMIN_ALLOWED_NETS` only; never through Cloudflare** | **loopback or `ADMIN_ALLOWED_NETS` only; never through Cloudflare** |
| Console | `/admin` (moderation) | `/operator` (run the queue) | both |
| Review, approve, approve with warning, reject, send back, see submitted links | yes | no | yes |
| Next track, open/close queue, paid-only, free order and reshuffle, end show, new show | no | yes | yes |
| Kill Video and the ChaosShield status page | yes | yes | yes |
| Users, exports, refunds, recall shows, ChaosShield settings | no | no | yes |

An administrator includes everything a moderator and an operator can do. The operator console never shows
submitted links or moderator notes, so whoever runs the queue is not tempted to open an unscreened link.

Submitting a song never needs an account. On the Mac itself, operators and administrators should also use
`https://chaosqueue.angel.xebec.ws` (the plain `http://localhost:8000` address is seen by the app as Docker's
gateway address, not as this machine).

## 7. Renewal and safety
- Put the certificate's expiry date in your calendar; re-run `scripts/make-csr.sh` (it refuses to overwrite
  an existing key, so move the old key aside first) or re-sign the same CSR, then restart Caddy.
- HSTS is sent by the app alone (Caddy adds none, so there is a single header). The default is one year; while a
  certificate or hostname is still being sorted out, put `HSTS_MAX_AGE=86400` in `.env` so a mistake can't lock
  browsers out for long, and remove it once things are stable.
- Keep `certs/*.key` out of backups that leave the machine, and never commit it (it is git-ignored).
