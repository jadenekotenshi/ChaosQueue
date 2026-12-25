import csv
import io

from sqlalchemy import select
from sqlalchemy.orm import Session

from . import payments
from .db import Show, Submission

HEADERS = [
    "Show", "ID", "Submitted (UTC)", "Name", "Email", "YouTube username", "First-time submitter", "Title", "Artist", "Note",
    "Type", "Link / File", "Tier", "Price", "Payment", "Paid with", "Status",
    "Moderator note", "Flashing warning", "Warning note", "Edits", "Terms accepted (UTC)", "Terms version",
    "Approved (UTC)", "Started (UTC)", "Played (UTC)", "Carried over from show", "Moved to paid queue by", "Edited by staff",
]


def _rows(db: Session, show_id: int | None = None) -> list[list]:
    """show_id=None exports every show."""
    names = {sh.id: sh.name for sh in db.scalars(select(Show))}
    q = select(Submission).order_by(Submission.id)
    if show_id is not None:
        q = q.where(Submission.show_id == show_id)
    out = []
    for s in db.scalars(q):
        out.append([
            names.get(s.show_id, ""), s.id,
            s.created_at.strftime("%Y-%m-%d %H:%M:%S"),
            s.submitter_name, s.submitter_email, s.youtube_username, "YES" if s.first_time else "", s.title, s.artist, s.note,
            s.source_type, s.source, s.tier_label,
            f"{s.price_cents / 100:.2f}", s.payment_status,
            payments.METHOD_LABELS.get(s.payment_method, "") if s.payment_status in ("paid", "refunded") else "", s.status,
            s.moderator_note, "YES" if s.warning else "", s.warning_note, s.edit_count,
            s.terms_accepted_at.strftime("%Y-%m-%d %H:%M:%S") if s.terms_accepted_at else "",
            s.terms_version,
            s.approved_at.strftime("%Y-%m-%d %H:%M:%S") if s.approved_at else "",
            s.started_at.strftime("%Y-%m-%d %H:%M:%S") if s.started_at else "",
            s.played_at.strftime("%Y-%m-%d %H:%M:%S") if s.played_at else "",
            names.get(s.carried_from, "") if s.carried_from else "", s.promoted_by, s.admin_edited_by,
        ])
    return out


def _safe(v):
    """Neutralise spreadsheet formula injection from user-supplied text."""
    if isinstance(v, str) and v[:1] in ("=", "+", "-", "@", "\t", "\r"):
        return "'" + v
    return v


def to_csv(db: Session, show_id: int | None = None) -> bytes:
    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow(HEADERS)
    for r in _rows(db, show_id):
        w.writerow([_safe(v) for v in r])
    return buf.getvalue().encode("utf-8-sig")  # BOM so Excel reads UTF-8


def to_xlsx(db: Session, show_id: int | None = None) -> bytes:
    from openpyxl import Workbook

    wb = Workbook()
    ws = wb.active
    ws.title = "Submissions"
    ws.append(HEADERS)
    for r in _rows(db, show_id):
        ws.append([_safe(v) for v in r])
    ws.freeze_panes = "A2"
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


def to_ods(db: Session, show_id: int | None = None) -> bytes:
    from odf.opendocument import OpenDocumentSpreadsheet
    from odf.table import Table, TableCell, TableRow
    from odf.text import P

    doc = OpenDocumentSpreadsheet()
    table = Table(name="Submissions")
    doc.spreadsheet.addElement(table)

    def add_row(values):
        tr = TableRow()
        for v in values:
            if isinstance(v, int):
                tc = TableCell(valuetype="float", value=v)
            else:
                tc = TableCell(valuetype="string")
            tc.addElement(P(text=str(v)))
            tr.addElement(tc)
        table.addElement(tr)

    add_row(HEADERS)
    for r in _rows(db, show_id):
        add_row(r)
    buf = io.BytesIO()
    doc.write(buf)
    return buf.getvalue()


FORMATS = {
    "csv": (to_csv, "text/csv; charset=utf-8"),
    "xlsx": (to_xlsx, "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"),
    "ods": (to_ods, "application/vnd.oasis.opendocument.spreadsheet"),
}
