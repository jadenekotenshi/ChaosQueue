"""Email notices to submitters (optional).

Used to confirm a new account's email address and to tell a signed-in submitter their song was sent back for changes.
Never sent to a guest or to an address that has not been confirmed. Off unless SMTP_HOST is set. Mail is sent from a
background task so a slow or broken mail server can never delay or fail a moderator's click; a failure is logged
(without the address) and the submitter can still see the request on their private status page.
"""
import logging
import re
import smtplib
import socket
import ssl
from email.message import EmailMessage
from email.utils import formataddr, parseaddr

from . import config

log = logging.getLogger("chaosqueue")
_ADDR = re.compile(r"^[^@\s<>\"',;]+@[^@\s<>\"',;]+\.[^@\s<>\"',;]+$")


def from_address() -> str:
    """The bare sender address. SMTP_FROM may be `queue@example.com` or `Name <queue@example.com>`; the display name
    always comes from the show's name, so only the address part is used. Falls back to SMTP_USER."""
    for raw in (config.SMTP_FROM, config.SMTP_USER):
        addr = parseaddr(raw or "")[1]
        if addr and _ADDR.match(addr):
            return addr
    return ""


def enabled() -> bool:
    return bool(config.SMTP_HOST and from_address())


def valid_address(addr: str) -> bool:
    """A plain single address: no names, no lists, no control characters (so it can't inject headers)."""
    addr = (addr or "").strip()
    return bool(addr) and len(addr) <= 254 and _ADDR.match(addr) is not None and parseaddr(addr)[1] == addr


def _one_line(text: str, limit: int) -> str:
    return " ".join((text or "").split())[:limit]


def _new(to: str, show_name: str, subject: str) -> EmailMessage:
    msg = EmailMessage()
    msg["Subject"] = _one_line(subject, 150)
    msg["From"] = formataddr((_one_line(show_name, 60), from_address()))
    msg["To"] = to
    return msg


def build_send_back(to: str, show_name: str, song: str, reason: str, link: str) -> EmailMessage:
    """`link` is the sign-in-protected "My songs" page: no secret is put in the email."""
    msg = _new(to, show_name, f"{show_name}: changes needed for your song submission")
    song = _one_line(song, 200) or "your song"
    msg.set_content(
        f"Hi,\n\n"
        f"The moderators looked at \"{song}\" and asked for a change before it can go in the queue:\n\n"
        f"{(reason or '').strip()[:1000]}\n\n"
        f"Sign in to fix and resubmit it:\n{link}\n\n"
        f"If you didn't submit a song to {_one_line(show_name, 60)}, you can ignore this message.\n")
    return msg


def build_verification(to: str, show_name: str, username: str, link: str) -> EmailMessage:
    msg = _new(to, show_name, f"{show_name}: please confirm your email address")
    msg.set_content(
        f"Hi {_one_line(username, 40)},\n\n"
        f"Please confirm your email address so we can tell you if a song of yours needs changes:\n\n{link}\n\n"
        f"The link works once and expires in {accounts_days()} days. If you didn't create an account at "
        f"{_one_line(show_name, 60)}, you can ignore this message and nothing will be sent to you again.\n")
    return msg


def accounts_days() -> int:
    from .accounts import EMAIL_TOKEN_DAYS
    return EMAIL_TOKEN_DAYS


def _deliver(msg: EmailMessage) -> None:
    """Hand one message to the mail server. Raises on any problem."""
    ctx = ssl.create_default_context()                            # always verify the server's certificate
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


def send(msg: EmailMessage) -> bool:
    """Send one message; never raises. True if the server accepted it."""
    if not enabled():
        return False
    try:
        _deliver(msg)
        return True
    except Exception as e:                                        # noqa: BLE001 - mail must never break the app
        log.warning("Could not send email notice (%s)", type(e).__name__)
        return False


def explain(e: Exception) -> str:
    """A plain-language reason for a failed send, for the administrator's test button. Never includes the password,
    the server's reply text, or anything else that could leak a secret."""
    host, port = config.SMTP_HOST, config.SMTP_PORT
    if isinstance(e, smtplib.SMTPAuthenticationError):
        return ("The mail server rejected the username or password. With Gmail, SMTP_PASSWORD must be an app password "
                "(16 characters, no spaces), not the account password, and 2-Step Verification must be on.")
    if isinstance(e, smtplib.SMTPSenderRefused):
        return "The mail server refused the From address. It usually has to be the same account as SMTP_USER."
    if isinstance(e, smtplib.SMTPRecipientsRefused):
        return "The mail server refused the recipient address."
    if isinstance(e, ssl.SSLError):
        return (f"The secure connection to {host}:{port} failed. Check SMTP_SECURITY: starttls goes with port 587, "
                f"ssl with port 465.")
    if isinstance(e, socket.gaierror):
        return f"Could not find the mail server \u201c{host}\u201d. Check SMTP_HOST."
    if isinstance(e, (TimeoutError, socket.timeout)):
        return f"The mail server at {host}:{port} didn't answer in time (a firewall may be blocking outgoing mail)."
    if isinstance(e, ConnectionRefusedError):
        return f"The mail server at {host}:{port} refused the connection. Check SMTP_PORT."
    if isinstance(e, smtplib.SMTPServerDisconnected):
        return f"The mail server at {host}:{port} hung up. Check SMTP_PORT and SMTP_SECURITY."
    if isinstance(e, smtplib.SMTPNotSupportedError):
        return "The mail server doesn't support that sign-in or encryption. Check SMTP_SECURITY."
    if isinstance(e, smtplib.SMTPResponseException):
        return f"The mail server refused the message (error code {e.smtp_code})."
    return f"The message could not be sent ({type(e).__name__})."


def build_test(to: str, show_name: str, who: str) -> EmailMessage:
    msg = _new(to, show_name, f"{show_name}: test email")
    msg.set_content(
        f"This is a test message from {_one_line(show_name, 60)}.\n\n"
        f"An administrator ({_one_line(who, 40)}) asked for it to check that email is set up. If you can read this, "
        f"confirmation links and send-back notices will reach people. Nothing needs doing.\n")
    return msg


def send_test(to: str, show_name: str, who: str) -> tuple[bool, str]:
    """Administrator's "send a test email": send one fixed message and say plainly how it went. (ok, message)"""
    if not config.SMTP_HOST:
        return False, "Email is off: SMTP_HOST isn't set in the server's .env."
    if not from_address():
        return False, "Email isn't fully set up: SMTP_FROM (or SMTP_USER) must be an email address."
    if not valid_address(to):
        return False, "That doesn't look like a valid email address."
    try:
        _deliver(build_test(to.strip(), show_name, who))
    except Exception as e:                                        # noqa: BLE001 - report it, never crash the page
        log.warning("Test email failed (%s)", type(e).__name__)
        return False, explain(e)
    return True, "The mail server accepted the test message. Check that inbox (and its spam folder) in a minute."


def send_back_notice(to: str, show_name: str, song: str, reason: str, link: str) -> None:
    """Background-task entry point."""
    if enabled() and valid_address(to):
        send(build_send_back(to.strip(), show_name, song, reason, link))


def send_verification(to: str, show_name: str, username: str, link: str) -> None:
    """Background-task entry point."""
    if enabled() and valid_address(to):
        send(build_verification(to.strip(), show_name, username, link))
