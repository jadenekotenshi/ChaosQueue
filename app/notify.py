"""Email notices to submitters (optional).

Only used to tell someone their song was sent back for changes. Off unless SMTP_HOST is set. Mail is sent from a
background task so a slow or broken mail server can never delay or fail a moderator's click; a failure is logged
(without the address) and the submitter can still see the request on their private status page.
"""
import logging
import re
import smtplib
import ssl
from email.message import EmailMessage
from email.utils import formataddr, parseaddr

from . import config

log = logging.getLogger("chaosqueue")
_ADDR = re.compile(r"^[^@\s<>\"',;]+@[^@\s<>\"',;]+\.[^@\s<>\"',;]+$")


def enabled() -> bool:
    return bool(config.SMTP_HOST and (config.SMTP_FROM or config.SMTP_USER))


def valid_address(addr: str) -> bool:
    """A plain single address: no names, no lists, no control characters (so it can't inject headers)."""
    addr = (addr or "").strip()
    return bool(addr) and len(addr) <= 254 and _ADDR.match(addr) is not None and parseaddr(addr)[1] == addr


def _one_line(text: str, limit: int) -> str:
    return " ".join((text or "").split())[:limit]


def build_send_back(to: str, show_name: str, song: str, reason: str, link: str) -> EmailMessage:
    msg = EmailMessage()
    msg["Subject"] = _one_line(f"{show_name}: changes needed for your song submission", 150)
    msg["From"] = formataddr((_one_line(show_name, 60), config.SMTP_FROM or config.SMTP_USER))
    msg["To"] = to
    song = _one_line(song, 200) or "your song"
    msg.set_content(
        f"Hi,\n\n"
        f"The moderators looked at \"{song}\" and asked for a change before it can go in the queue:\n\n"
        f"{(reason or '').strip()[:1000]}\n\n"
        f"You can fix and resubmit it here (this link is private to you, please don't share it):\n{link}\n\n"
        f"If you didn't submit a song to {_one_line(show_name, 60)}, you can ignore this message.\n")
    return msg


def send(msg: EmailMessage) -> bool:
    """Send one message; never raises. True if the server accepted it."""
    if not enabled():
        return False
    try:
        ctx = ssl.create_default_context()                        # always verify the server's certificate
        if config.SMTP_SECURITY == "ssl":
            smtp = smtplib.SMTP_SSL(config.SMTP_HOST, config.SMTP_PORT, timeout=15, context=ctx)
        else:
            smtp = smtplib.SMTP(config.SMTP_HOST, config.SMTP_PORT, timeout=15)
        with smtp:
            if config.SMTP_SECURITY == "starttls":
                smtp.starttls(context=ctx)
            if config.SMTP_USER:
                smtp.login(config.SMTP_USER, config.SMTP_PASSWORD)
            smtp.send_message(msg)
        return True
    except Exception as e:                                        # noqa: BLE001 - mail must never break the app
        log.warning("Could not send email notice (%s)", type(e).__name__)
        return False


def send_back_notice(to: str, show_name: str, song: str, reason: str, link: str) -> None:
    """Background-task entry point."""
    if enabled() and valid_address(to):
        send(build_send_back(to.strip(), show_name, song, reason, link))
