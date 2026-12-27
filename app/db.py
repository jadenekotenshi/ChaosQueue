import random
import secrets
from datetime import datetime, timezone

from sqlalchemy import DateTime, Float, Integer, String, Text, UniqueConstraint, create_engine, inspect, text, select
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, sessionmaker

from . import config


def utcnow() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


class Base(DeclarativeBase):
    pass


class Submission(Base):
    __tablename__ = "submissions"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    show_id: Mapped[int] = mapped_column(Integer, default=0, index=True)
    warning: Mapped[int] = mapped_column(Integer, default=0)            # moderator flagged: flashing lights
    warning_note: Mapped[str] = mapped_column(String(200), default="")
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    submitter_name: Mapped[str] = mapped_column(String(120))
    submitter_email: Mapped[str] = mapped_column(String(254), default="")
    youtube_username: Mapped[str] = mapped_column(String(100), default="")       # as typed, without a leading "@"
    youtube_key: Mapped[str] = mapped_column(String(100), default="", index=True)  # case-insensitive, for recognising people
    user_id: Mapped[int] = mapped_column(Integer, default=0, index=True)           # the signed-in account that submitted it (0 = a guest)
    first_time: Mapped[int] = mapped_column(Integer, default=0)                  # 1 = never seen this username before
    title: Mapped[str] = mapped_column(String(200), default="")
    artist: Mapped[str] = mapped_column(String(200), default="")
    note: Mapped[str] = mapped_column(Text, default="")

    source_type: Mapped[str] = mapped_column(String(10))  # link | file
    url: Mapped[str] = mapped_column(String(2000), default="")
    file_name: Mapped[str] = mapped_column(String(100), default="")  # stored name
    original_filename: Mapped[str] = mapped_column(String(255), default="")

    tier: Mapped[str] = mapped_column(String(10), default="free")  # free | skip | super
    price_cents: Mapped[int] = mapped_column(Integer, default=0)
    # none (free) | pending | paid | refunded
    payment_status: Mapped[str] = mapped_column(String(10), default="none")
    stripe_session_id: Mapped[str] = mapped_column(String(200), default="")
    stripe_payment_intent: Mapped[str] = mapped_column(String(200), default="")
    payment_method: Mapped[str] = mapped_column(String(10), default="")     # card | cashapp | paypal | venmo ("" = before there was a choice: Stripe)
    paypal_order_id: Mapped[str] = mapped_column(String(64), default="")
    paypal_capture_id: Mapped[str] = mapped_column(String(64), default="")

    # pending (moderation) | needs_edit (sent back to submitter) | approved
    # | playing | played | rejected | removed | held (set aside for a future show)
    status: Mapped[str] = mapped_column(String(10), default="pending")
    moderator_note: Mapped[str] = mapped_column(Text, default="")
    held_status: Mapped[str] = mapped_column(String(10), default="")    # status to return to when a held song is carried over
    carried_from: Mapped[int] = mapped_column(Integer, default=0)       # show it was carried over from (0 = not carried over)
    approved_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    played_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)

    # Secret link the submitter uses to view / edit their submission
    edit_token: Mapped[str] = mapped_column(String(64), default=lambda: secrets.token_urlsafe(24), index=True)
    edit_count: Mapped[int] = mapped_column(Integer, default=0)
    admin_edited_by: Mapped[str] = mapped_column(String(80), default="")   # staff member who last corrected the link/title for them
    # "Title / Artist" as last approved, while a submitter's change of only those words waits for a moderator
    retitled_from: Mapped[str] = mapped_column(String(410), default="")
    updated_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    erased_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)   # personal details erased on request (erase.py)
    # Consent record: submitter attested to rights + agreed to the terms
    terms_accepted_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    terms_version: Mapped[str] = mapped_column(String(20), default="")
    started_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    shuffle_key: Mapped[float] = mapped_column(Float, default=random.random)
    # Moved from the free queue into the paid queue by an operator (no payment taken). queue_ts is the position key
    # inside the paid queue: the approval time as a POSIX timestamp, or a hand-picked value between two neighbours.
    queue_ts: Mapped[float | None] = mapped_column(Float, nullable=True)
    # Link fetching (see linkfetch.py): "" = not applicable | queued | fetching | done | platform | not_media | blocked
    # | too_big | failed. A fetched link becomes a file submission ("done"); the others stay ordinary links.
    fetch_status: Mapped[str] = mapped_column(String(12), default="", index=True)
    fetch_note: Mapped[str] = mapped_column(String(200), default="")
    # Malware scan (malware.py): the stored file name that was found clean, and "" | infected | failed (can't be checked)
    malware_checked: Mapped[str] = mapped_column(String(100), default="")
    malware_status: Mapped[str] = mapped_column(String(10), default="")
    # While ChaosShield is off, a moderator decides whether an uploaded video's picture may be shown. Tied to the exact
    # file they looked at, so a changed file needs another look.
    video_ok_sha: Mapped[str] = mapped_column(String(64), default="")
    video_ok_by: Mapped[str] = mapped_column(String(80), default="")
    promoted_by: Mapped[str] = mapped_column(String(80), default="")
    promoted_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)

    @property
    def source(self) -> str:
        return self.url if self.source_type == "link" else self.original_filename

    @property
    def tier_label(self) -> str:
        return config.TIERS[self.tier]["label"]


class TermsRevision(Base):
    """One saved wording of the terms (checkbox sentence + /terms page). The newest row is the current wording."""
    __tablename__ = "terms_revisions"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    version: Mapped[str] = mapped_column(String(20))
    checkbox_text: Mapped[str] = mapped_column(Text, default="")
    page_text: Mapped[str] = mapped_column(Text, default="")
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    created_by: Mapped[str] = mapped_column(String(60), default="")


class Screening(Base):
    """One ChaosShield screening job / result. Kept separate from the submission's
    queue position, payment and moderation status."""
    __tablename__ = "screenings"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    submission_id: Mapped[int] = mapped_column(Integer, index=True)
    file_name: Mapped[str] = mapped_column(String(100), index=True)      # stored upload that was scanned
    media_sha256: Mapped[str] = mapped_column(String(64), default="", index=True)
    status: Mapped[str] = mapped_column(String(20), default="PENDING", index=True)
    progress: Mapped[float] = mapped_column(Float, default=0.0)
    profile_id: Mapped[str] = mapped_column(String(20), default="enhanced")
    settings_hash: Mapped[str] = mapped_column(String(32), default="")
    engine_version: Mapped[str] = mapped_column(String(20), default="")
    report_json: Mapped[str] = mapped_column(Text, default="")
    error: Mapped[str] = mapped_column(Text, default="")
    audio_file: Mapped[str] = mapped_column(String(100), default="")     # derived audio-only copy
    priority: Mapped[int] = mapped_column(Integer, default=0)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    started_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    # An administrator watched a blocked video and allowed it. Kept on the result itself, so it can't outlive it: a new
    # file, another scan or another profile makes a new row without it.
    override_by: Mapped[str] = mapped_column(String(40), default="")
    override_reason: Mapped[str] = mapped_column(String(200), default="")
    override_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)

    @property
    def report(self) -> dict:
        import json
        try:
            return json.loads(self.report_json) if self.report_json else {}
        except ValueError:
            return {}


class Show(Base):
    """One show (a night's queue). Exactly one show is current (ended_at IS NULL); the others are saved."""
    __tablename__ = "shows"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    name: Mapped[str] = mapped_column(String(120))
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    ended_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    settings_json: Mapped[str] = mapped_column(Text, default="")     # queue state saved when the show is archived


class User(Base):
    __tablename__ = "users"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    username: Mapped[str] = mapped_column(String(40), unique=True, index=True)
    password_hash: Mapped[str] = mapped_column(String(300))
    role: Mapped[str] = mapped_column(String(20), default="moderator")     # submitter | moderator | operator | administrator
    active: Mapped[int] = mapped_column(Integer, default=1)
    email: Mapped[str] = mapped_column(String(254), default="")            # where "your song was sent back" notices go
    email_verified: Mapped[int] = mapped_column(Integer, default=0)       # notices are only sent once this is 1
    email_token_hash: Mapped[str] = mapped_column(String(64), default="") # SHA-256 of the one-time verification link token
    email_token_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    links_json: Mapped[str] = mapped_column(Text, default="")              # social media links (profile_links.py)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    last_login_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)


class SocialIdentity(Base):
    """A Google, Apple or Facebook sign-in connected to an account. `subject` is the person's permanent id there."""
    __tablename__ = "social_identities"
    __table_args__ = (UniqueConstraint("provider", "subject"),)
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    user_id: Mapped[int] = mapped_column(Integer, index=True)
    provider: Mapped[str] = mapped_column(String(20))
    subject: Mapped[str] = mapped_column(String(255))
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)


class LoginAttempt(Base):
    """One row per sign-in attempt (never the password). The username is what was typed, cut short, because people
    sometimes type something else into that box."""
    __tablename__ = "login_attempts"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, index=True)
    username: Mapped[str] = mapped_column(String(40), default="")
    user_id: Mapped[int] = mapped_column(Integer, default=0)                  # 0 = no such account
    role: Mapped[str] = mapped_column(String(20), default="")
    ip: Mapped[str] = mapped_column(String(64), default="", index=True)
    via_cloudflare: Mapped[int] = mapped_column(Integer, default=0)
    outcome: Mapped[str] = mapped_column(String(8), default="failure")        # success | failure
    reason: Mapped[str] = mapped_column(String(20), default="")
    user_agent: Mapped[str] = mapped_column(String(200), default="")


class Draft(Base):
    """A guest's submission kept while they log in or sign up (see drafts.py). Never shown to anyone else."""
    __tablename__ = "drafts"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    token_hash: Mapped[str] = mapped_column(String(64), unique=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, index=True)
    data: Mapped[str] = mapped_column(Text, default="{}")                      # what they typed, as JSON
    file_name: Mapped[str] = mapped_column(String(120), default="")
    original_filename: Mapped[str] = mapped_column(String(255), default="")
    malware_checked: Mapped[str] = mapped_column(String(120), default="")
    terms_version: Mapped[str] = mapped_column(String(64), default="")         # the version they agreed to


class AuditEntry(Base):
    """Which signed-in user did what (see audit.py). Usernames are copied in so entries survive renames and deletions."""
    __tablename__ = "audit_log"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, index=True)
    user_id: Mapped[int] = mapped_column(Integer, default=0, index=True)
    username: Mapped[str] = mapped_column(String(40), default="")
    role: Mapped[str] = mapped_column(String(20), default="")
    action: Mapped[str] = mapped_column(String(80), default="", index=True)     # the route, e.g. /admin/{sub_id}/approve
    method: Mapped[str] = mapped_column(String(6), default="")
    target: Mapped[str] = mapped_column(String(200), default="")
    detail: Mapped[str] = mapped_column(String(300), default="")
    status: Mapped[int] = mapped_column(Integer, default=0)
    outcome: Mapped[str] = mapped_column(String(8), default="done")             # done | refused
    ip: Mapped[str] = mapped_column(String(64), default="")
    via_cloudflare: Mapped[int] = mapped_column(Integer, default=0)


class Setting(Base):
    __tablename__ = "settings"
    key: Mapped[str] = mapped_column(String(40), primary_key=True)
    value: Mapped[str] = mapped_column(String(200), default="")


DEFAULTS = {"queue_state": "open", "paid_only": "0", "free_order": "fifo",
            "shield_on": "", "shield_profile": "enhanced", "shield_armed": "0", "shield_killed": "0",
            "shield_heartbeat": "", "obs_status": "", "link_playback": "", "last_shuffle": "",
            "free_max": "", "max_queue": "", "user_max": "", "user_free_max": "", "autostart_hold": "0", "skip_price_cents": "", "super_price_cents": "", "public_access": "1",
            "malware_blocked": "0", "malware_last": ""}


def get_setting(db, key: str) -> str:
    row = db.get(Setting, key)
    return row.value if row else DEFAULTS[key]


def set_setting(db, key: str, value: str) -> None:
    row = db.get(Setting, key)
    if row:
        row.value = value
    else:
        db.add(Setting(key=key, value=value))
    db.commit()


_NEW_USER_COLUMNS = {
    "email": "VARCHAR(254) DEFAULT ''", "email_verified": "INTEGER DEFAULT 0",
    "email_token_hash": "VARCHAR(64) DEFAULT ''", "email_token_at": "DATETIME",
    "links_json": "TEXT DEFAULT ''",
}

_NEW_SCREENING_COLUMNS = {
    "override_by": "VARCHAR(40) DEFAULT ''", "override_reason": "VARCHAR(200) DEFAULT ''", "override_at": "DATETIME",
}

_NEW_COLUMNS = {
    "edit_token": "VARCHAR(64) DEFAULT ''", "edit_count": "INTEGER DEFAULT 0",
    "updated_at": "DATETIME", "terms_accepted_at": "DATETIME",
    "terms_version": "VARCHAR(20) DEFAULT ''", "started_at": "DATETIME",
    "shuffle_key": "FLOAT DEFAULT 0.5", "show_id": "INTEGER DEFAULT 0", "warning": "INTEGER DEFAULT 0", "warning_note": "VARCHAR(200) DEFAULT ''",
    "youtube_username": "VARCHAR(100) DEFAULT ''", "youtube_key": "VARCHAR(100) DEFAULT ''", "first_time": "INTEGER DEFAULT 0",
    "held_status": "VARCHAR(10) DEFAULT ''", "carried_from": "INTEGER DEFAULT 0",
    "queue_ts": "FLOAT", "promoted_by": "VARCHAR(80) DEFAULT ''", "promoted_at": "DATETIME",
    "user_id": "INTEGER DEFAULT 0",
    "admin_edited_by": "VARCHAR(80) DEFAULT ''", "retitled_from": "VARCHAR(410) DEFAULT ''", "erased_at": "DATETIME",
    "fetch_status": "VARCHAR(12) DEFAULT ''", "fetch_note": "VARCHAR(200) DEFAULT ''",
    "payment_method": "VARCHAR(10) DEFAULT ''", "paypal_order_id": "VARCHAR(64) DEFAULT ''", "paypal_capture_id": "VARCHAR(64) DEFAULT ''",
    "malware_checked": "VARCHAR(100) DEFAULT ''", "malware_status": "VARCHAR(10) DEFAULT ''",
    "video_ok_sha": "VARCHAR(64) DEFAULT ''", "video_ok_by": "VARCHAR(80) DEFAULT ''",
}


def _migrate(eng) -> None:
    """Add columns introduced after the first release (SQLite, no Alembic)."""
    have = {c["name"] for c in inspect(eng).get_columns("submissions")}
    with eng.begin() as conn:
        for name, ddl in _NEW_COLUMNS.items():
            if name not in have:
                conn.execute(text(f"ALTER TABLE submissions ADD COLUMN {name} {ddl}"))
        conn.execute(text("CREATE INDEX IF NOT EXISTS ix_submissions_youtube_key ON submissions (youtube_key)"))
        conn.execute(text("CREATE INDEX IF NOT EXISTS ix_submissions_user_id ON submissions (user_id)"))
        if inspect(eng).has_table("users"):
            have_users = {c["name"] for c in inspect(eng).get_columns("users")}
            for name, ddl in _NEW_USER_COLUMNS.items():
                if name not in have_users:
                    conn.execute(text(f"ALTER TABLE users ADD COLUMN {name} {ddl}"))
        if inspect(eng).has_table("screenings"):
            have_scr = {c["name"] for c in inspect(eng).get_columns("screenings")}
            for name, ddl in _NEW_SCREENING_COLUMNS.items():
                if name not in have_scr:
                    conn.execute(text(f"ALTER TABLE screenings ADD COLUMN {name} {ddl}"))
        for sid, in conn.execute(text("SELECT id FROM submissions WHERE edit_token IS NULL OR edit_token = ''")).all():
            conn.execute(text("UPDATE submissions SET edit_token=:t WHERE id=:i"),
                         {"t": secrets.token_urlsafe(24), "i": sid})


engine = None
SessionLocal = None


def init_db() -> None:
    global engine, SessionLocal
    config.DATA_DIR.mkdir(parents=True, exist_ok=True)
    config.UPLOAD_DIR.mkdir(parents=True, exist_ok=True)
    engine = create_engine(
        config.DATABASE_URL, connect_args={"check_same_thread": False}
    )
    SessionLocal = sessionmaker(bind=engine, expire_on_commit=False)
    Base.metadata.create_all(engine)
    _migrate(engine)


def get_db():
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()
