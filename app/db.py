from datetime import datetime, timezone

from sqlalchemy import DateTime, Integer, String, Text, create_engine
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, sessionmaker

from . import config


def utcnow() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


class Base(DeclarativeBase):
    pass


class Submission(Base):
    __tablename__ = "submissions"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    submitter_name: Mapped[str] = mapped_column(String(120))
    submitter_email: Mapped[str] = mapped_column(String(254), default="")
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

    # pending (moderation) | approved | rejected | played
    status: Mapped[str] = mapped_column(String(10), default="pending")
    moderator_note: Mapped[str] = mapped_column(Text, default="")
    approved_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    played_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)

    @property
    def source(self) -> str:
        return self.url if self.source_type == "link" else self.original_filename

    @property
    def tier_label(self) -> str:
        return config.TIERS[self.tier]["label"]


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


def get_db():
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()
