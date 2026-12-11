"""👻 Ghosting view: applied > 15 days ago and still no reply (same rule as the Mac app)."""
from datetime import date, timedelta

from jobhunter.views import GHOSTING_DAYS, apply_label, classify, ghost_days, is_ghosting


def job(**kw):
    base = {"id": 1, "title": "Support", "company": "Acme", "status": "beworben"}
    base.update(kw)
    return base


def days_ago(n: int) -> str:
    return (date.today() - timedelta(days=n)).isoformat()


def test_threshold_is_15_days():
    assert GHOSTING_DAYS == 15
    assert is_ghosting(job(applied_date=days_ago(15)))
    assert not is_ghosting(job(applied_date=days_ago(14)))


def test_only_status_beworben_ghosts():
    assert not is_ghosting(job(status="gespraech", applied_date=days_ago(30)))
    assert not is_ghosting(job(status="angebot", applied_date=days_ago(30)))
    assert not is_ghosting(job(status="absage", applied_date=days_ago(30)))


def test_reply_stops_ghosting():
    for kind in ("absage", "einladung", "unterlagen", "rueckfrage"):
        assert not is_ghosting(job(applied_date=days_ago(30), reply_kind=kind)), kind
    # Eingangsbestätigung / Sonstiges are no real answers -> still ghosting
    for kind in ("eingang", "sonstiges"):
        assert is_ghosting(job(applied_date=days_ago(30), reply_kind=kind)), kind


def test_falls_back_to_status_updated_at():
    assert is_ghosting(job(status_updated_at=days_ago(20) + "T09:00:00+00:00"))
    assert not is_ghosting(job())


def test_classify_and_label():
    old = job(id=1, applied_date=days_ago(20))
    fresh = job(id=2, applied_date=days_ago(2))
    sent_old = job(id=3, status="neu", applied_date=days_ago(20))
    assert classify(old, set(), []) == "ghosting"
    assert classify(fresh, set(), []) == "applied"
    assert classify(sent_old, {3}, []) == "applied"  # only beworben ghosts
    assert ghost_days(old) == 20
    assert apply_label(old, "ghosting") == "👻 Ghosting – keine Antwort seit 20 Tagen"
