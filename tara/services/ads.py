"""Meta ads assistant (steps 8b and 9): draft -> create PAUSED -> owner activates.

* Aditya drafts audience, budget and copy from an approved post.
* OWNER/ADMIN creates it on Meta with every object PAUSED (dry-run by default).
* Only the OWNER can activate. Leads from click-to-WhatsApp land in ``leads``.
"""
from __future__ import annotations

import json
import os
import uuid

from .. import db
from ..ai import router
from ..config import get_settings
from ..integrations import meta
from ..security import User, audit, require
from . import brand
from .review import ReviewError, assert_publishable


class AdError(Exception):
    pass


def max_daily_budget() -> int:
    return int(os.environ.get("TARA_MAX_DAILY_AD_BUDGET_INR", "2000") or 2000)


def draft_ad(actor: User, item_id: int, goal: str = "WhatsApp enquiries") -> int:
    actor = require(actor, "ads.draft")
    profile = brand.require_reviewed_profile()
    with db.connect() as conn:
        item = db.one(conn, "SELECT * FROM content_items WHERE id = ?", (item_id,))
        if not item or not item["approved_version_id"]:
            raise ReviewError("Ads can only be made from an approved post.")
        v = assert_publishable(conn, item_id, item["approved_version_id"])

    def offline() -> str:
        return json.dumps({
            "name": f"{profile['name']} - {item['theme']} - CTWA",
            "daily_budget_inr": 500, "duration_days": 7,
            "audience": {"countries": ["IN"], "age_min": 21, "age_max": 35,
                         "interests_hint": profile.get("audience") or "job seekers, students, young professionals"},
            "primary_text": v["caption"].split("\n")[0][:120] + " Message us on WhatsApp to get started.",
            "headline": (profile.get("tagline") or profile["name"])[:40],
        })

    prompt = (f"Draft a Meta click-to-WhatsApp ad from this approved post.\n{brand.brand_brief(profile)}\n"
              f"Goal: {goal}\nPost caption: {v['caption']}\n"
              f"Keep daily budget between 200 and {max_daily_budget()} INR. "
              'Return JSON {"name","daily_budget_inr","duration_days","audience":{"countries":["IN"],'
              '"cities":[],"age_min","age_max","interests_hint"},"primary_text","headline"}. No invented claims.')
    res = router.text("ads.draft", prompt, want_json=True, offline=offline, validate=router.parse_json)
    d = res.json()
    budget = max(100, min(int(d.get("daily_budget_inr") or 500), max_daily_budget()))
    with db.connect() as conn:
        cur = conn.execute(
            "INSERT INTO ad_campaigns (item_id, version_id, name, objective, daily_budget_inr, duration_days, audience, "
            "primary_text, headline, status, created_by, created_at) VALUES (?,?,?,?,?,?,?,?,?, 'draft', ?, ?)",
            (item_id, v["id"], str(d.get("name"))[:120], "CLICK_TO_WHATSAPP", budget,
             int(d.get("duration_days") or 7), db.dumps(d.get("audience") or {}),
             brand.clean_text(d.get("primary_text"), profile), brand.clean_text(d.get("headline"), profile),
             actor.id, db.now_iso()),
        )
        ad_id = int(cur.lastrowid)
        audit(conn, actor.id, "ad.drafted", "ad_campaign", ad_id, {"item_id": item_id, "provider": res.provider})
    return ad_id


def update_draft(actor: User, ad_id: int, daily_budget_inr: int, primary_text: str, headline: str,
                 age_min: int, age_max: int) -> None:
    actor = require(actor, "ads.draft")
    if not (100 <= daily_budget_inr <= max_daily_budget()):
        raise AdError(f"Daily budget must be between 100 and {max_daily_budget()} INR.")
    with db.connect() as conn:
        ad = db.one(conn, "SELECT * FROM ad_campaigns WHERE id = ?", (ad_id,))
        if not ad or ad["status"] != "draft":
            raise AdError("Only draft ads can be edited.")
        aud = db.loads(ad["audience"], {})
        aud.update({"age_min": age_min, "age_max": age_max})
        conn.execute("UPDATE ad_campaigns SET daily_budget_inr=?, primary_text=?, headline=?, audience=? WHERE id=?",
                     (daily_budget_inr, primary_text, headline, db.dumps(aud), ad_id))
        audit(conn, actor.id, "ad.edited", "ad_campaign", ad_id, {"daily_budget_inr": daily_budget_inr})


def create_paused(actor: User, ad_id: int) -> dict:
    actor = require(actor, "ads.create_paused")
    with db.connect() as conn:
        ad = db.one(conn, "SELECT * FROM ad_campaigns WHERE id = ?", (ad_id,))
        if not ad or ad["status"] not in {"draft", "failed"}:
            raise AdError("Only draft ads can be created on Meta.")
        v = assert_publishable(conn, ad["item_id"], ad["version_id"])
    if get_settings().live_ads:
        try:
            ids = meta.create_paused_ctwa_campaign(ad["name"], ad["daily_budget_inr"], db.loads(ad["audience"], {}),
                                                  ad["primary_text"], ad["headline"], v["image_path"])
            mode, status, err = "live", "paused", None
        except meta.MetaError as exc:
            ids, mode, status, err = {}, "live", "failed", str(exc)
    else:
        tag = uuid.uuid4().hex[:8]
        ids = {k: f"dryrun-{k}-{tag}" for k in ("campaign_id", "adset_id", "creative_id", "ad_id")}
        mode, status, err = "dry_run", "paused", None
    with db.connect() as conn:
        conn.execute("UPDATE ad_campaigns SET status=?, mode=?, meta_campaign_id=?, meta_adset_id=?, "
                     "meta_creative_id=?, meta_ad_id=?, last_error=? WHERE id=?",
                     (status, mode, ids.get("campaign_id"), ids.get("adset_id"), ids.get("creative_id"),
                      ids.get("ad_id"), err, ad_id))
        audit(conn, actor.id, f"ad.create_{status}", "ad_campaign", ad_id, {"mode": mode, **ids, "error": err})
    if err:
        raise AdError(err)
    return ids


def activate(actor: User, ad_id: int) -> None:
    actor = require(actor, "ads.activate")  # OWNER only
    with db.connect() as conn:
        ad = db.one(conn, "SELECT * FROM ad_campaigns WHERE id = ?", (ad_id,))
        if not ad or ad["status"] != "paused":
            raise AdError("Only paused ads can be activated.")
        assert_publishable(conn, ad["item_id"], ad["version_id"])
    if ad["mode"] == "live":
        meta.set_status([ad["meta_ad_id"], ad["meta_adset_id"], ad["meta_campaign_id"]], "ACTIVE")
    with db.connect() as conn:
        conn.execute("UPDATE ad_campaigns SET status='active', activated_by=?, activated_at=? WHERE id=?",
                     (actor.id, db.now_iso(), ad_id))
        audit(conn, actor.id, "ad.activated", "ad_campaign", ad_id, {"mode": ad["mode"]})


def pause(actor: User, ad_id: int) -> None:
    actor = require(actor, "ads.create_paused")
    with db.connect() as conn:
        ad = db.one(conn, "SELECT * FROM ad_campaigns WHERE id = ?", (ad_id,))
        if not ad or ad["status"] != "active":
            raise AdError("Only active ads can be paused.")
    if ad["mode"] == "live":
        meta.set_status([ad["meta_campaign_id"]], "PAUSED")
    with db.connect() as conn:
        conn.execute("UPDATE ad_campaigns SET status='paused' WHERE id=?", (ad_id,))
        audit(conn, actor.id, "ad.paused", "ad_campaign", ad_id)


def list_ads() -> list[dict]:
    with db.connect() as conn:
        return db.rows(conn, "SELECT a.*, v.image_path, v.version_no FROM ad_campaigns a "
                             "JOIN content_versions v ON v.id = a.version_id ORDER BY a.id DESC")
