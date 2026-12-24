"""Keep secrets out of the access log.

uvicorn writes one line per request, including the query string, e.g.

    172.18.0.1:51000 - "GET /shield/player/state?key=<OBS player key> HTTP/1.1" 200

Anyone who can read the container log (or a pasted excerpt of it) would then hold the OBS player key. The same goes
for a submitter's private edit link, which is a path: /s/<token>. This filter rewrites those values to "***" before
the line is formatted. The rest of the line is left alone so the log stays useful for troubleshooting.

It is installed on uvicorn's own loggers when the app is imported. If masking ever fails, the line is withheld
rather than written unmasked.
"""
import logging
import re

MASK = "***"

# Query-string parameters whose values are secrets (matched case-insensitively, whole name only).
SECRET_PARAMS = (
    "key", "g", "token", "access_token", "refresh_token", "id_token", "secret", "client_secret",
    "password", "passwd", "pwd", "sig", "signature", "auth", "apikey", "api_key", "session", "sid",
    "payerid",                            # PayPal adds the payer's account number on the way back
    "code", "state",                      # the answer from Google, Apple or Facebook
)
_QUERY = re.compile(r"([?&;](?:" + "|".join(SECRET_PARAMS) + r")=)[^&;\s\"'#]*", re.IGNORECASE)
# A submitter's private link: /s/<token>, /s/<token>/edit (only at the start of a path or request line).
_EDIT_LINK = re.compile(r"(^|[\s\"'])(/(?:s|verify)/)[^/?#\s\"']+")


def mask(text: str) -> str:
    """Replace secret values in a path, query string or whole log line with ***."""
    text = _QUERY.sub(lambda m: m.group(1) + MASK, text)
    return _EDIT_LINK.sub(lambda m: m.group(1) + m.group(2) + MASK, text)


class MaskSecrets(logging.Filter):
    def filter(self, record: logging.LogRecord) -> bool:
        try:
            if isinstance(record.args, tuple):
                record.args = tuple(mask(a) if isinstance(a, str) else a for a in record.args)
            elif isinstance(record.args, dict):
                record.args = {k: mask(v) if isinstance(v, str) else v for k, v in record.args.items()}
            if isinstance(record.msg, str):
                record.msg = mask(record.msg)
        except Exception:                                   # never write a line we could not clean
            record.msg, record.args = "[log line withheld: masking failed]", ()
        return True


def install() -> None:
    """Idempotent: attach the filter to uvicorn's request and error loggers."""
    for name in ("uvicorn.access", "uvicorn.error"):
        lg = logging.getLogger(name)
        if not any(isinstance(f, MaskSecrets) for f in lg.filters):
            lg.addFilter(MaskSecrets())
