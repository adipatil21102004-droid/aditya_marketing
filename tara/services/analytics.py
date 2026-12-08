"""Analytics (step 10) and leads.

Live mode pulls Instagram insights (Graph API) and campaign insights
(Marketing API). Dry-run creates clearly labelled SIMULATED numbers so the
whole loop (report -> learning -> next plan) can be tried without accounts.
"""
from __future__ import annotations

import random
from datetime import date, datetime, timedelta, timezone

from .. import db
from ..integrations import meta, whatsapp
from ..security import User, audit, require
from . import learning

FORMAT_FACTOR = {"reel": 1.7, "image": 1.0, "text": 0.5}
PLATFORM_FACTOR = {"instagram": 1.2, "facebook": 0.8, "linkedin": 0.9}


def _simulated_post(p: dict, item: dict) -> dict:
    rng = random.Random(p["id"] * 7919)
    base = rng.randint(300, 1500) * FORMAT_FACTOR.get(item["format"], 1) * PLATFORM_FACTOR.get(p["platform"], 1)
    if item.get("festival"):
        base *= 1.3
    reach = int(base)
    rate = rng.uniform(0.03, 0.08) * (1.2 if item["format"] == "reel" else 1)
    eng = int(reach * rate)
    likes = int(eng * 0.7)
    return {"reach": reach, "impressions": int(reach * rng.uniform(1.2, 1.6)), "likes": likes,
            "comments": int(eng * 0.08), "shares": int(eng * 0.1), "saves": eng - likes - int(eng * 0.18),
            "clicks": int(reach * rng.uniform(0.005, 0.02))}


def refresh(actor: User) -> dict:
    actor = require(actor, "analytics.refresh")
    posts = ads_done = new_leads = 0
    with db.connect() as conn:
        pubs = db.rows(conn, "SELECT p.*, i.format, i.theme, i.festival FROM publish_log p "
                             "JOIN content_items i ON i.id = p.item_id WHERE p.status = 'published'")
        ad_rows = db.rows(conn, "SELECT * FROM ad_campaigns WHERE activated_at IS NOT NULL")
    for p in pubs:
        simulated = p["mode"] != "live"
        if simulated:
            m = _simulated_post(p, p)
        elif p["platform"] == "instagram" and p["external_id"]:
            try:
                m = meta.instagram_insights(p["external_id"])
            except meta.MetaError:
                continue
        else:
            continue
        with db.connect() as conn:
            conn.execute("DELETE FROM metrics WHERE entity_type = 'post' AND entity_id = ?", (p["id"],))
            conn.execute(
                "INSERT INTO metrics (entity_type, entity_id, item_id, platform, format, theme, date, reach, impressions, "
                "likes, comments, shares, saves, clicks, simulated, fetched_at) "
                "VALUES ('post',?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (p["id"], p["item_id"], p["platform"], p["format"], p["theme"], p["ts"][:10], m.get("reach", 0),
                 m.get("impressions", 0), m.get("likes", 0), m.get("comments", 0), m.get("shares", 0),
                 m.get("saves", 0), m.get("clicks", 0), 1 if simulated else 0, db.now_iso()))
        posts += 1
    for ad in ad_rows:
        simulated = ad["mode"] != "live"
        if simulated:
            started = datetime.fromisoformat(ad["activated_at"])
            days = max(1, min(ad["duration_days"], (datetime.now(timezone.utc) - started).days + 1))
            rng = random.Random(ad["id"] * 104729 + days)
            spend = round(ad["daily_budget_inr"] * days * rng.uniform(0.85, 1.0), 2)
            reach = int(spend * rng.uniform(8, 14))
            m = {"spend_inr": spend, "reach": reach, "impressions": int(reach * 1.5),
                 "clicks": int(reach * 0.02), "leads": max(1, int(spend / rng.uniform(60, 120)))}
        else:
            try:
                m = meta.campaign_insights(ad["meta_campaign_id"])
            except meta.MetaError:
                continue
        with db.connect() as conn:
            conn.execute("DELETE FROM metrics WHERE entity_type = 'ad' AND entity_id = ?", (ad["id"],))
            conn.execute("INSERT INTO metrics (entity_type, entity_id, item_id, platform, date, reach, impressions, "
                         "clicks, leads, spend_inr, simulated, fetched_at) VALUES ('ad',?,?,?,?,?,?,?,?,?,?,?)",
                         (ad["id"], ad["item_id"], "meta_ads", date.today().isoformat(), m["reach"],
                          m["impressions"], m["clicks"], m["leads"], m["spend_inr"], 1 if simulated else 0,
                          db.now_iso()))
            if simulated:
                have = conn.execute("SELECT COUNT(*) FROM leads WHERE campaign_id = ? AND simulated = 1",
                                    (ad["id"],)).fetchone()[0]
                for n in range(have, m["leads"]):
                    conn.execute("INSERT INTO leads (campaign_id, name, phone, message, source, simulated, created_at) "
                                 "VALUES (?,?,?,?, 'whatsapp_ctwa', 1, ?)",
                                 (ad["id"], f"Simulated lead {n + 1}", f"+91 90000 {ad['id']:02d}{n:03d}",
                                  "Hi, I saw your ad and want to know more.", db.now_iso()))
                    new_leads += 1
        ads_done += 1
    with db.connect() as conn:
        learning.refresh_performance(conn)
        audit(conn, actor.id, "analytics.refreshed", None, None,
              {"posts": posts, "ads": ads_done, "new_simulated_leads": new_leads})
    return {"posts": posts, "ads": ads_done, "new_leads": new_leads}


def totals(since: str | None = None) -> dict:
    where, params = ("WHERE date >= ?", (since,)) if since else ("", ())
    with db.connect() as conn:
        post = db.one(conn, f"SELECT COUNT(*) AS posts, COALESCE(SUM(reach),0) AS reach, "
                            f"COALESCE(SUM(likes+comments+shares+saves),0) AS engagement, COALESCE(MAX(simulated),0) AS sim "
                            f"FROM metrics {where}{' AND' if where else 'WHERE'} entity_type='post'", params)
        ad = db.one(conn, f"SELECT COALESCE(SUM(spend_inr),0) AS spend, COALESCE(SUM(leads),0) AS leads, "
                          f"COALESCE(SUM(reach),0) AS reach FROM metrics {where}{' AND' if where else 'WHERE'} "
                          f"entity_type='ad'", params)
    rate = post["engagement"] / post["reach"] if post["reach"] else 0
    cpl = ad["spend"] / ad["leads"] if ad["leads"] else 0
    return {**post, "eng_rate": rate, "ad_spend": ad["spend"], "leads": ad["leads"], "ad_reach": ad["reach"],
            "cost_per_lead": cpl}


def by_dimension(dim: str) -> list[dict]:
    assert dim in {"format", "platform", "theme"}
    with db.connect() as conn:
        return db.rows(conn, f"SELECT {dim}, COUNT(*) AS posts, SUM(reach) AS reach, "
                             f"SUM(likes+comments+shares+saves) AS engagement, "
                             f"ROUND(1.0*SUM(likes+comments+shares+saves)/MAX(SUM(reach),1), 4) AS eng_rate "
                             f"FROM metrics WHERE entity_type='post' GROUP BY {dim} ORDER BY eng_rate DESC")


def top_posts(limit: int = 5) -> list[dict]:
    with db.connect() as conn:
        return db.rows(conn, "SELECT m.*, v.caption, v.image_path FROM metrics m JOIN content_items i ON i.id = m.item_id "
                             "LEFT JOIN content_versions v ON v.id = i.approved_version_id WHERE m.entity_type='post' "
                             "ORDER BY (m.likes+m.comments+m.shares+m.saves) DESC LIMIT ?", (limit,))


def past_results_text() -> str:
    rows = by_dimension("format")
    if not rows:
        return "- No published results yet."
    lines = [f"- {r['format']}: {r['posts']} posts, reach {r['reach']}, engagement rate {r['eng_rate']:.1%}" for r in rows]
    t = totals()
    if t["leads"]:
        lines.append(f"- Ads: {t['leads']} leads for INR {t['ad_spend']:.0f} (INR {t['cost_per_lead']:.0f}/lead)")
    return "\n".join(lines)


def weekly_report() -> str:
    since = (date.today() - timedelta(days=7)).isoformat()
    week, all_time = totals(since), totals()
    fmt = by_dimension("format")
    plat = by_dimension("platform")
    sim = " (SIMULATED numbers from dry-run mode)" if all_time["sim"] else ""
    lines = [f"**Weekly report{sim}**", "",
             f"- Last 7 days: {week['posts']} posts measured, reach {week['reach']:,}, "
             f"engagement rate {week['eng_rate']:.1%}.",
             f"- All time: {all_time['posts']} posts, reach {all_time['reach']:,}; ads spent "
             f"INR {all_time['ad_spend']:,.0f} for {all_time['leads']} leads"
             + (f" (INR {all_time['cost_per_lead']:.0f} per lead)." if all_time["leads"] else ".")]
    if fmt:
        lines.append(f"- Best format: **{fmt[0]['format']}** at {fmt[0]['eng_rate']:.1%} engagement.")
    if plat:
        lines.append(f"- Best platform: **{plat[0]['platform']}** at {plat[0]['eng_rate']:.1%}.")
    if fmt or plat:
        lines += ["", "**What changes next month:** the planner now gives more slots to the best format and "
                      "platform, and applies what you changed in edits."]
    if not fmt and not all_time["leads"]:
        lines = ["No results yet. Publish an approved post (dry-run is fine), then press Refresh analytics."]
    return "\n".join(lines)


# ------------------------------------------------------------ leads
def list_leads(actor: User) -> list[dict]:
    require(actor, "leads.view")
    with db.connect() as conn:
        return db.rows(conn, "SELECT l.*, a.name AS campaign FROM leads l LEFT JOIN ad_campaigns a "
                             "ON a.id = l.campaign_id ORDER BY l.id DESC")


def ingest_whatsapp(payload: dict) -> int:
    """Store leads from a WhatsApp Cloud API webhook. No replies are sent."""
    n = 0
    with db.connect() as conn:
        for lead in whatsapp.parse_leads(payload):
            camp = db.one(conn, "SELECT id FROM ad_campaigns WHERE meta_ad_id = ?", (lead["ad_id"],)) \
                if lead["ad_id"] else None
            conn.execute("INSERT INTO leads (campaign_id, name, phone, message, source, simulated, created_at) "
                         "VALUES (?,?,?,?,?,0,?)", (camp["id"] if camp else None, lead["name"], lead["phone"],
                                                    lead["message"], lead["source"], db.now_iso()))
            n += 1
        if n:
            audit(conn, None, "leads.ingested", "lead", None, {"count": n})
    return n
