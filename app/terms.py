"""Configurable terms & conditions.

An administrator edits two texts: the sentence next to the checkbox on the submission form, and the full /terms
page. Every save is a new *revision*; each submission records the version its submitter agreed to. With no
revision saved, the built-in default wording below is used.

Text format (kept deliberately small, and always HTML-escaped, so it can't inject markup):
  ## Heading            a heading (on its own line)
  - item                a bulleted list (every line of the block starts with "- ")
  **bold**              bold
  [text](https://...)   a link (http(s) or a path on this site such as /terms); opens in a new tab
  blank line            starts a new paragraph
  {show_name}           replaced by the show's name
"""
import re
from typing import NamedTuple

from markupsafe import Markup, escape
from sqlalchemy import select
from sqlalchemy.orm import Session

from . import config
from .db import TermsRevision, utcnow

MAX_CHECKBOX, MAX_PAGE = 1000, 20000

DEFAULT_CHECKBOX = (
    "I confirm that I created this music or have permission from the rights holders to have it played on the "
    "livestream and its replay, that it has no flashing/strobing visuals, and I agree to the "
    "[Terms & Conditions](/terms).")

DEFAULT_PAGE = """Draft submission guidelines for {show_name}; the hosts should have them reviewed before launch.

## 1. Permission to share

By submitting music you confirm that you are the creator of the material, or that you are authorized by the rights holders to have it played on this livestream **and in its archived replay**. If you are unsure whether you have that permission, do not submit it.

If the material has known copyright restrictions, a Content ID claim, or any other issue that could cause a platform to mute, block or strike the stream, you must tell us in the note field when you submit. We may decline or stop playback of anything that could jeopardize the channel.

## 2. What you may submit

- Original music, AI-assisted music and hybrid work are all welcome, in any genre.
- Submissions must follow the rules of the platform we stream on (for example YouTube's Community Guidelines).
- No hate speech, targeted harassment, sexually explicit imagery, graphic violence, malicious links, phishing or deceptive content.
- Explicit lyrics or mature themes may be considered at the hosts' discretion.

## 3. Photosensitivity & accessibility

One of our hosts has photosensitive epilepsy. **Videos with flashing lights, strobing or rapid repetitive flashes will not be played.** If your video contains these, send an audio-only version or a version with static artwork. Moderators may screen submissions for this before playback.

## 4. Moderation

Every submission is reviewed by a moderator before it is queued. Moderators may approve a submission, ask you to edit it (you can use your private submission link to do so), or reject it. Edited submissions go back through review. Being in the queue is not a guarantee of playback: free submissions depend on queue availability and remaining show time, and we may stop or skip any song at our discretion.

Please do not pressure the hosts or moderators for preferential treatment. Harassment or abuse of the hosts, moderators or other participants may result in removal of your submissions and a ban.

## 5. Paid skips

- A Skip or Priority Skip buys placement in the paid queue (Priority Skip at the front of it). It does not buy automatic approval: the submission must still meet these guidelines.
- Payments are final and non-refundable, except where required by law or where the hosts decide otherwise.
- If your submission cannot be played because of a content problem, flashing lights, copyright concerns or a technical problem with the file or link, you may correct or replace it **without buying another skip**. You are responsible for providing compliant, playable material.
- Only use the official submission page for this show. The hosts and moderators will never ask for your password or verification codes.

## 6. Your information

We store your name, email address (if given), the submission you send, your payment status and a record of when you agreed to these terms. Your email is used for your payment receipt and, if needed, to contact you about your submission. Card details are handled by our payment provider; we never see or store them. Your name, the song title and artist may be shown publicly on the queue page and on the livestream overlay.

## 7. Changes

We may update these terms. The version you agreed to is recorded with your submission."""


class Terms(NamedTuple):
    version: str
    checkbox: str
    page: str
    is_default: bool


DEFAULT = Terms(config.TERMS_VERSION, DEFAULT_CHECKBOX, DEFAULT_PAGE, True)

_LINK = re.compile(r"\[([^\]]+)\]\((/(?!/)[^\s)*]*|https?://[^\s)*]+)\)")
_BOLD = re.compile(r"\*\*(.+?)\*\*")


def _fill(text: str, show_name: str) -> str:
    return text.replace("{show_name}", show_name)


def render_inline(text: str, show_name: str = "") -> Markup:
    """Escape everything, then turn **bold** and safe [links](...) into markup. Only http(s) and site-relative URLs
    become links (no javascript:, no protocol-relative //host)."""
    s = str(escape(_fill(text, show_name)))
    s = _LINK.sub(lambda m: f'<a href="{m.group(2)}" target="_blank" rel="noopener noreferrer">{m.group(1)}</a>', s)
    s = _BOLD.sub(r"<strong>\1</strong>", s)
    return Markup(s)


def render_page(text: str, show_name: str = "") -> Markup:
    out = []
    norm = text.replace("\r\n", "\n").replace("\r", "\n").strip()
    for block in re.split(r"\n\s*\n", norm):
        lines = [ln.rstrip() for ln in block.split("\n") if ln.strip()]
        if not lines:
            continue
        if all(ln.startswith("- ") for ln in lines):
            out.append("<ul>" + "".join(f"<li>{render_inline(ln[2:], show_name)}</li>" for ln in lines) + "</ul>")
            continue
        rest = lines
        if lines[0].startswith("## "):
            out.append(f"<h2>{render_inline(lines[0][3:], show_name)}</h2>")
            rest = lines[1:]
        if rest:
            out.append("<p>" + "<br>".join(str(render_inline(ln, show_name)) for ln in rest) + "</p>")
    return Markup("".join(out))


def _clean(checkbox: str, page: str) -> tuple[str, str]:
    return " ".join(checkbox.split()), page.replace("\r\n", "\n").replace("\r", "\n").strip()


def validate(checkbox: str, page: str) -> str:
    """Return an error message, or "" when both texts are acceptable."""
    checkbox, page = _clean(checkbox, page)
    if not checkbox:
        return "The checkbox sentence can't be empty: it is what the submitter agrees to."
    if not page:
        return "The Terms & Conditions page can't be empty."
    if len(checkbox) > MAX_CHECKBOX:
        return f"The checkbox sentence is too long (max {MAX_CHECKBOX} characters)."
    if len(page) > MAX_PAGE:
        return f"The Terms & Conditions page is too long (max {MAX_PAGE} characters)."
    return ""


def latest(db: Session) -> TermsRevision | None:
    return db.scalars(select(TermsRevision).order_by(TermsRevision.id.desc())).first()


def current(db: Session) -> Terms:
    rev = latest(db)
    if rev is None:
        return DEFAULT
    return Terms(rev.version, rev.checkbox_text, rev.page_text,
                 rev.version == config.TERMS_VERSION and (rev.checkbox_text, rev.page_text) == (DEFAULT_CHECKBOX, DEFAULT_PAGE))


def save(db: Session, checkbox: str, page: str, who: str) -> tuple[Terms | None, str]:
    """Save a new revision. Returns (terms, "") or (None, reason). Saving unchanged text changes nothing."""
    err = validate(checkbox, page)
    if err:
        return None, err
    checkbox, page = _clean(checkbox, page)
    cur = current(db)
    if (checkbox, page) == (cur.checkbox, cur.page):
        return cur, "No changes: that is already the current wording."
    rev = TermsRevision(version=utcnow().strftime("%Y-%m-%d %H:%M:%S"), checkbox_text=checkbox, page_text=page,
                        created_by=who[:60])
    db.add(rev)
    db.commit()
    return current(db), ""


def reset(db: Session, who: str) -> tuple[Terms, str]:
    """Go back to the built-in wording (kept in the history; submissions made under it keep the original version)."""
    cur = current(db)
    if cur.is_default:
        return cur, "Already using the default wording."
    db.add(TermsRevision(version=config.TERMS_VERSION, checkbox_text=DEFAULT_CHECKBOX, page_text=DEFAULT_PAGE,
                         created_by=who[:60]))
    db.commit()
    return current(db), ""


def history(db: Session, limit: int = 25) -> list[TermsRevision]:
    return list(db.scalars(select(TermsRevision).order_by(TermsRevision.id.desc()).limit(limit)))
