# Administrator certificates (for a site hosted on the internet)

Administrators normally work only from the local network. A server on the internet has none, so there each
administrator's device gets its own **certificate**: a small file installed once in the browser or phone.

To act as an administrator you then need **both** the password and a certificate issued to that username. This is
checked at login and on every page. Everyone else (submitters, moderators, operators) logs in as before.

| Piece | Where |
|---|---|
| Signing key `ca.key`, and the `.p12` files | your own computer only, **never the server** |
| `ca.crt` (public) | server: `/etc/caddy/admin-ca.crt` |
| `allowed.txt` (which certificates are accepted, and whose) | server: `admin-certs/allowed.txt` next to `docker-compose.yml` |
| `ADMIN_CERT_PROXY_KEY` (Caddy proves itself to the app) | server: `.env` and Caddy's settings, the same value |

**Not for a site behind a Cloudflare Tunnel or proxy:** Cloudflare ends the secure connection itself, so the certificate
never arrives. The app refuses administrators who come through Cloudflare. The app's port must be reachable only by
Caddy (`127.0.0.1:8000`, as in `docker-compose.yml`).

## Set up
1. On your computer, once per site (keep the folder private and backed up):
   ```
   deploy/clientcert/admin-cert.sh ~/queue-admin-ca init
   deploy/clientcert/admin-cert.sh ~/queue-admin-ca issue admin laptop
   ```
   `admin` is the username, `laptop` any name for the device. You choose a password for the `.p12` file.
2. Copy `allowed.txt` to `admin-certs/` on the server, and `ca.crt` to `/etc/caddy/admin-ca.crt`.
3. In `.env`, set `ADMIN_CERT_PROXY_KEY` (`openssl rand -hex 32`), add `docker-compose.clientcert.yml` to the compose
   files, and recreate the app.
4. Set up Caddy from `deploy/clientcert/Caddyfile.example`. It holds the key, so: `chown root:caddy`, `chmod 640`.
   Then `caddy validate --config /etc/caddy/Caddyfile` and `systemctl reload caddy`.

## Install it on a device
Move the `.p12` over a private route (AirDrop, USB), then delete the copy. The browser asks once which certificate to use.
- **Mac (Safari, Chrome):** open the file; it goes into Keychain Access, *login* keychain.
- **Windows (Edge, Chrome):** open the file, choose *Current User*, accept the defaults.
- **Firefox (any computer):** Settings → Privacy & Security → View Certificates → Your Certificates → Import.
- **iPhone, iPad:** open the file, then Settings → General → VPN & Device Management → install. Use Safari.
- **Android:** Settings → Security → Encryption & credentials → Install a certificate → VPN & app user certificate.

Restart the browser if it doesn't ask.

## Lost device, or someone leaves
```
deploy/clientcert/admin-cert.sh ~/queue-admin-ca list
deploy/clientcert/admin-cert.sh ~/queue-admin-ca revoke 24941103d82a
```
Copy `allowed.txt` to the server again. It works at once, even if they are logged in. Certificates last two years; issue
a new one before then (use a new device name).

## Shut down public access
With certificates on, this button turns away everyone without one, including moderators. OBS stops updating too, unless
its network is in `ADMIN_ALLOWED_NETS`.

## Can't log in?
- *Invalid username or password* with the right password: the browser sent no certificate, or one issued to another
  username. The login history says "local-network-only account signed in from outside".
- Refused in Chrome although the certificate is installed: Caddy must have QUIC (HTTP/3) turned off, as in
  `Caddyfile.example` (`protocols h1 h2`). Chrome can't send a certificate over QUIC. Quit and reopen Chrome afterwards.
- The page doesn't open at all: the certificate is expired or from another site's authority.
- Locked out completely: `docker compose exec app python -m app.users_cli` manages accounts from the server.
