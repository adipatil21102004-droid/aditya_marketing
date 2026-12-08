"""End-to-end: plan -> drafts -> review -> lock -> schedule -> publish -> ads -> analytics -> learning."""
from datetime import datetime, timedelta
from pathlib import Path

import pytest

from tara import db
from tara.security import PermissionDenied
from tara.services import ads, analytics, creative, learning, planner, publishing, review
from tara.services.review import ReviewError


def test_full_loop(users, brand_ready):
    mm, cc, ap, ap2, admin, owner = (users[k] for k in ("mm", "cc", "ap", "ap2", "admin", "owner"))
    pid = planner.plan_month(mm, "2027-01", "More sign-ups")
    items = planner.plan_items(pid)
    assert items and all(i["date"].startswith("2027-01") for i in items)
    assert any(i["festival"] == "Republic Day" for i in items)

    img = next(i for i in items if i["format"] == "image")
    reel = next(i for i in items if i["format"] == "reel")
    creative.create_draft(cc, img["id"])
    creative.create_draft(cc, reel["id"])
    it = review.get_item(img["id"])
    assert Path(it["current"]["image_path"]).exists()
    r = review.get_item(reel["id"])["current"]
    assert r["script"] and (r["video_path"] is None or Path(r["video_path"]).exists())

    # creator cannot approve; review needs submit first
    review.submit_for_review(cc, img["id"])
    with pytest.raises(PermissionDenied):
        review.approve(cc, img["id"], it["current_version_id"])

    # approver edits (new version) -> cannot approve own edit -> another approver approves
    v2 = review.edit(ap, img["id"], "Short caption. Try MirroResume.", ["#BrihatLabs"], "shorter")
    with pytest.raises(PermissionDenied, match="cannot approve a version you created"):
        review.approve(ap, img["id"], v2)
    with pytest.raises(ReviewError, match="changed"):
        review.approve(ap2, img["id"], it["current_version_id"])  # stale v1
    review.approve(ap2, img["id"], v2)
    assert review.get_item(img["id"])["approved_version_id"] == v2

    # skip reel -> archived + learning
    review.submit_for_review(cc, reel["id"])
    review.skip(ap, reel["id"], "too generic")
    assert review.get_item(reel["id"])["status"] == "skipped"

    # only owner/admin schedule; auto-publish off -> due post becomes ready, not published
    with pytest.raises(PermissionDenied):
        publishing.schedule(mm, img["id"], ["instagram"], datetime.now())
    sids = publishing.schedule(admin, img["id"], ["instagram", "linkedin"], datetime.now() - timedelta(minutes=1))
    assert publishing.run_due() == {"ready": 2, "published": 0, "failed": 0}
    with db.connect() as conn:
        assert conn.execute("SELECT COUNT(*) FROM publish_log").fetchone()[0] == 0
    with pytest.raises(PermissionDenied):
        publishing.publish_now(ap, sids[0])
    for sid in sids:
        out = publishing.publish_now(admin, sid)
        assert out["status"] == "published" and out["mode"] == "dry_run"
    assert review.get_item(img["id"])["status"] == "published"

    # ads: draft -> paused -> only owner activates
    ad_id = ads.draft_ad(mm, img["id"])
    with pytest.raises(PermissionDenied):
        ads.create_paused(mm, ad_id)
    ads.create_paused(admin, ad_id)
    ad = next(a for a in ads.list_ads() if a["id"] == ad_id)
    assert ad["status"] == "paused" and ad["meta_campaign_id"].startswith("dryrun")
    with pytest.raises(PermissionDenied):
        ads.activate(admin, ad_id)
    ads.activate(owner, ad_id)

    # analytics + learning
    res = analytics.refresh(owner)
    assert res["posts"] == 2 and res["ads"] == 1 and res["new_leads"] >= 1
    assert analytics.totals()["sim"] == 1
    assert "SIMULATED" in analytics.weekly_report()
    prefs = learning.preferences_text()
    assert "shorter" in prefs and "reel" in prefs
    assert learning.format_weights()["reel"] < 1.0

    # audit trail has the key events
    with db.connect() as conn:
        actions = {r["action"] for r in db.rows(conn, "SELECT action FROM audit_log")}
    for a in ("plan.created", "draft.created", "review.approved", "review.edited", "review.skipped",
              "schedule.created", "publish.published", "ad.create_paused", "ad.activated", "analytics.refreshed"):
        assert a in actions, a


def test_edit_after_approval_clears_approval(users, approved_item):
    v_old = review.get_item(approved_item)["approved_version_id"]
    v_new = review.edit(users["mm"], approved_item, "Changed after approval", ["#x"], "late change")
    item = review.get_item(approved_item)
    assert item["status"] == "in_review" and item["approved_version_id"] is None and v_new != v_old
    with pytest.raises(ReviewError):
        publishing.schedule(users["owner"], approved_item, ["instagram"], datetime.now())


def test_schedule_requires_approval(users, brand_ready):
    iid = creative.create_item(users["cc"], "instagram", "image", "unapproved idea")
    creative.create_draft(users["cc"], iid)
    with pytest.raises(ReviewError):
        publishing.schedule(users["owner"], iid, ["instagram"], datetime.now())


def test_tampered_media_blocks_publish(users, approved_item):
    sids = publishing.schedule(users["owner"], approved_item, ["instagram"], datetime.now())
    path = review.get_item(approved_item)["current"]["image_path"]
    Path(path).write_bytes(b"tampered")
    with pytest.raises(ReviewError, match="changed on disk"):
        publishing.publish_now(users["owner"], sids[0])


def test_auto_publish_on_publishes_at_time(users, approved_item, monkeypatch):
    monkeypatch.setenv("TARA_AUTO_PUBLISH", "true")
    publishing.schedule(users["admin"], approved_item, ["facebook"], datetime.now() - timedelta(minutes=1))
    assert publishing.run_due()["published"] == 1


def test_live_mode_calls_official_api_with_approved_version(users, approved_item, monkeypatch):
    from tara.integrations import meta

    monkeypatch.setenv("TARA_OFFLINE", "0")
    monkeypatch.setenv("TARA_PUBLISH_MODE", "live")
    calls = []
    monkeypatch.setattr(meta, "publish_instagram", lambda v, text: calls.append((v["id"], text)) or "ig_123")
    sids = publishing.schedule(users["owner"], approved_item, ["instagram"], datetime.now())
    out = publishing.publish_now(users["owner"], sids[0])
    assert out == {"status": "published", "mode": "live", "external_id": "ig_123",
                   "note": "Published via Instagram Graph API."}
    assert calls[0][0] == review.get_item(approved_item)["approved_version_id"]


def test_live_mode_failure_is_recorded(users, approved_item, monkeypatch):
    monkeypatch.setenv("TARA_OFFLINE", "0")
    monkeypatch.setenv("TARA_PUBLISH_MODE", "live")
    sids = publishing.schedule(users["owner"], approved_item, ["instagram"], datetime.now())
    out = publishing.publish_now(users["owner"], sids[0])  # no tokens configured
    assert out["status"] == "failed" and "not connected" in out["note"]
