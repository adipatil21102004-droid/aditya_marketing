"""Monthly content planner (step 4): brand + Indian festivals + past results.

Creates a ``content_plans`` row and ``content_items`` in status ``planned``.
Nothing is generated or published here; drafts are created in step 5.
"""
from __future__ import annotations

import calendar
import json
from datetime import date, timedelta

from .. import db
from ..ai import router
from ..security import User, audit, require
from . import analytics, brand, festivals, learning

PLATFORMS = ("instagram", "facebook", "linkedin")
FORMATS = ("image", "reel", "text")

THEMES = [
    "Product spotlight", "How-to tip", "Behind the scenes", "Myth vs fact",
    "Customer question answered", "Quick checklist", "Founder note", "Feature walkthrough",
]


class PlanError(Exception):
    pass


def _month_bounds(month: str) -> tuple[date, date]:
    try:
        y, m = (int(x) for x in month.split("-"))
        first = date(y, m, 1)
    except ValueError as exc:
        raise PlanError("Month must look like 2027-01") from exc
    return first, date(y, m, calendar.monthrange(y, m)[1])


def _offline_plan(month: str, profile: dict, fests: list[dict], posts_per_week: int) -> list[dict]:
    first, last = _month_bounds(month)
    weights = learning.format_weights()
    perf = learning.summary()["performance"].get("platform", {})
    plat_order = sorted(PLATFORMS, key=lambda p: -perf.get(p, 0)) if perf else list(PLATFORMS)
    products = profile.get("products") or ["our product"]
    weekdays = {3: [0, 2, 4], 2: [1, 4], 4: [0, 1, 3, 4], 5: [0, 1, 2, 3, 4]}.get(posts_per_week, [0, 2, 4])
    items: list[dict] = []
    fest_by_date = {}
    for f in fests:
        if f["kind"] in {"festival", "national"} or "Day" in f["name"]:
            fest_by_date.setdefault(f["date"], f["name"])
    # festival posts first
    for d, name in sorted(fest_by_date.items()):
        items.append({"date": d, "platform": "instagram", "format": "image", "theme": "Festival greeting",
                      "festival": name,
                      "idea": f"{name} greeting from {profile['name']} tied to {products[0].split('(')[0].strip()}"})
    taken = set(fest_by_date)
    i = 0
    d = first
    fmt_cycle = sorted(FORMATS, key=lambda f: -weights.get(f, 0))
    while d <= last:
        if d.weekday() in weekdays and d.isoformat() not in taken:
            theme = THEMES[i % len(THEMES)]
            product = products[i % len(products)].split("(")[0].strip()
            platform = plat_order[i % len(plat_order)]
            fmt = fmt_cycle[1] if i % 3 == 1 else fmt_cycle[0]
            if fmt == "reel":
                platform = "instagram"
            items.append({"date": d.isoformat(), "platform": platform, "format": fmt, "theme": theme,
                          "festival": None, "idea": f"{theme}: {product}"})
            i += 1
        d += timedelta(days=1)
    return sorted(items, key=lambda x: x["date"])


def _validate(items: list, month: str) -> list[dict]:
    first, last = _month_bounds(month)
    out = []
    for it in items:
        try:
            d = date.fromisoformat(str(it["date"])[:10])
        except (KeyError, ValueError):
            continue
        if not (first <= d <= last):
            continue
        platform = str(it.get("platform", "instagram")).lower()
        fmt = str(it.get("format", "image")).lower()
        out.append({
            "date": d.isoformat(),
            "platform": platform if platform in PLATFORMS else "instagram",
            "format": fmt if fmt in FORMATS else "image",
            "theme": str(it.get("theme") or "Post")[:80],
            "festival": (str(it["festival"])[:80] if it.get("festival") else None),
            "idea": str(it.get("idea") or "")[:300],
        })
    if not out:
        raise ValueError("plan had no valid items")
    return out


def plan_month(actor: User, month: str, goals: str = "", posts_per_week: int = 3) -> int:
    actor = require(actor, "plan.create")
    profile = brand.require_reviewed_profile()
    _month_bounds(month)
    fests = festivals.for_month(month)
    past = analytics.past_results_text()
    prefs = learning.preferences_text()

    prompt = (
        f"Plan a {month} social media calendar with about {posts_per_week} posts per week plus posts on "
        f"relevant festival days.\n\n{brand.brand_brief(profile)}\n\nGOALS: {goals or 'grow awareness and leads'}\n"
        f"FESTIVALS & DAYS THIS MONTH: {json.dumps(fests)}\nPAST RESULTS:\n{past}\nOWNER PREFERENCES:\n{prefs}\n\n"
        "Only use festivals that fit the brand. Platforms: instagram, facebook, linkedin. "
        "Formats: image, reel, text (no reels on linkedin). "
        'Return JSON {"summary": "...", "items": [{"date": "YYYY-MM-DD", "platform": "...", '
        '"format": "...", "theme": "...", "festival": null or "name", "idea": "one line"}]}'
    )

    def offline() -> str:
        items = _offline_plan(month, profile, fests, posts_per_week)
        return json.dumps({"summary": f"{len(items)} posts for {month}: {sum(1 for x in items if x['festival'])} "
                                      f"festival posts, the rest rotate themes and products. Built offline from "
                                      f"the brand profile, festival calendar and learned preferences.",
                           "items": items})

    res = router.text("plan.month", prompt, want_json=True, offline=offline,
                      validate=lambda t: _validate(router.parse_json(t)["items"], month))
    data = res.json()
    items = _validate(data["items"], month)
    with db.connect() as conn:
        cur = conn.execute(
            "INSERT INTO content_plans (month, goals, summary, provider, created_by, created_at) VALUES (?,?,?,?,?,?)",
            (month, goals, data.get("summary", ""), res.provider, actor.id, db.now_iso()),
        )
        plan_id = int(cur.lastrowid)
        for it in items:
            conn.execute(
                "INSERT INTO content_items (plan_id, date, platform, format, theme, festival, idea, status, "
                "created_by, created_at) VALUES (?,?,?,?,?,?,?, 'planned', ?, ?)",
                (plan_id, it["date"], it["platform"], it["format"], it["theme"], it["festival"], it["idea"],
                 actor.id, db.now_iso()),
            )
        audit(conn, actor.id, "plan.created", "content_plan", plan_id,
              {"month": month, "items": len(items), "provider": res.provider})
    return plan_id


def festive_campaign(actor: User, festival_query: str) -> int:
    """Short 3-post campaign (teaser, day-of, follow-up) around the next matching festival."""
    actor = require(actor, "plan.create")
    profile = brand.require_reviewed_profile()
    q = festival_query.lower().strip()
    match = None
    for f in festivals.upcoming(days=400):
        if q and (q in f["name"].lower() or f["name"].lower() in q):
            match = f
            break
    if not match:
        raise PlanError(f"No upcoming festival matches '{festival_query}'.")
    d = date.fromisoformat(match["date"])
    product = (profile.get("products") or ["our product"])[0].split("(")[0].strip()
    items = [
        {"date": (d - timedelta(days=3)).isoformat(), "platform": "instagram", "format": "reel",
         "theme": "Festival teaser", "idea": f"Countdown to {match['name']} with {product}"},
        {"date": d.isoformat(), "platform": "instagram", "format": "image",
         "theme": "Festival greeting", "idea": f"{match['name']} wishes from {profile['name']}"},
        {"date": (d + timedelta(days=2)).isoformat(), "platform": "linkedin", "format": "image",
         "theme": "Festival follow-up", "idea": f"What {match['name']} teaches us about fresh starts, and {product}"},
    ]
    with db.connect() as conn:
        cur = conn.execute(
            "INSERT INTO content_plans (month, goals, summary, provider, created_by, created_at) VALUES (?,?,?,?,?,?)",
            (match["date"][:7], f"Festive campaign: {match['name']}",
             f"3-post campaign around {match['name']} on {match['date']}", "planner", actor.id, db.now_iso()),
        )
        plan_id = int(cur.lastrowid)
        for it in items:
            conn.execute(
                "INSERT INTO content_items (plan_id, date, platform, format, theme, festival, idea, status, "
                "created_by, created_at) VALUES (?,?,?,?,?,?,?, 'planned', ?, ?)",
                (plan_id, it["date"], it["platform"], it["format"], it["theme"], match["name"], it["idea"],
                 actor.id, db.now_iso()),
            )
        audit(conn, actor.id, "plan.festive_campaign", "content_plan", plan_id, {"festival": match["name"]})
    return plan_id


def list_plans() -> list[dict]:
    with db.connect() as conn:
        return db.rows(conn, "SELECT p.*, (SELECT COUNT(*) FROM content_items i WHERE i.plan_id = p.id) AS items "
                             "FROM content_plans p ORDER BY p.id DESC")


def plan_items(plan_id: int) -> list[dict]:
    with db.connect() as conn:
        return db.rows(conn, "SELECT * FROM content_items WHERE plan_id = ? ORDER BY date", (plan_id,))
