"""The moderator page's filter: one box over every list, by track or submitter. (Its behaviour was checked in a browser.)"""
import os, re, tempfile
os.environ.update(DATA_DIR=tempfile.mkdtemp(), ADMIN_PASSWORD="correct horse battery",
                  PAYMENT_MODE="mock", BASE_URL="http://localhost:8000", SECRET_KEY="x" * 40)
from html import unescape
from test_linkfetch import _song_with, c, guest          # noqa: F401


def filter_texts(page):
    return [unescape(t) for t in re.findall(r'<li class="row" data-filter="([^"]*)"', page)]


def test_every_list_can_be_filtered_by_track_and_submitter(c):
    for status, kw in (("approved", dict(tier="skip", price_cents=700, payment_status="paid")), ("approved", {}), ("played", {}),
                       ("pending", {}), ("needs_edit", {}), ("held", {}), ("rejected", {}), ("removed", {})):
        _song_with(status, title=f"Track {status}", artist="Band", submitter_name="Robin", youtube_username="robin_live", **kw)
    page = c.get("/admin").text
    texts = filter_texts(page)
    assert len(texts) == page.count('<li class="row"')                          # no row is left out of the filter
    for status in ("approved", "played", "pending", "needs_edit", "held", "rejected", "removed"):
        assert any(t.startswith(f"Track {status} Band Robin") and "@robin_live" in t for t in texts), status
    assert 'id="qfilter"' in page and "/static/filter.js" in page


def test_filter_text_is_escaped(c):
    _song_with("pending", title='"><script>alert(1)</script>', submitter_name="O'Neil & \"Co\"")
    page = c.get("/admin").text
    assert "<script>alert" not in page
    assert any("O'Neil & \"Co\"" in t and "<script>" in t for t in filter_texts(page))


def test_the_filter_is_for_the_moderator_page_only(c):
    _song_with("approved", title="Public song", submitter_email="private@example.com")
    public = guest("203.0.113.150").get("/queue").text
    assert "data-filter" not in public and "private@example.com" not in public


def test_a_waiting_filter_does_not_hold_up_refreshes_or_get_remembered_as_a_fold(c):
    admin, fold, js = (c.get(f"/static/{n}.js").text for n in ("admin", "fold", "filter"))
    assert "a.id === 'qfilter'" in admin and "dataset.filtered" in fold
    assert "sessionStorage" in js and "fetch(" not in js and "innerHTML" not in js       # stays in the tab; text only
