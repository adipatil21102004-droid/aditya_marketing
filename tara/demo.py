"""Seed data for the demo walkthrough (Brihat Labs)."""
from __future__ import annotations

from datetime import date, datetime, timedelta

from . import db
from .security import User, _create_user, audit
from .services import ads, analytics, brand, creative, planner, publishing, review

# Snapshot of https://www.brihatlabs.com/ taken 2026-12-08. The Brand page can
# re-scrape the live site at any time. Colours are placeholders: the site
# publishes no palette, so the owner should set real brand colours.
BRIHAT_PROFILE = {
    "name": "BrihatLabs",
    "website": "https://www.brihatlabs.com/",
    "tagline": "Super Intelligence Simplified",
    "description": ("BrihatLabs is an AI product company in Bengaluru that builds AI agents: software that plans "
                    "a task, uses tools and finishes it. Built around agents, made for people."),
    "products": ["MirroResume (live): free ATS-readable resume builder, about ten minutes, data stays in your browser",
                 "mocknowai (live): AI mock interviewer with voice interviews, follow-ups and a scored report",
                 "Dhruva (coming soon): AI career guide",
                 "Custom AI agents for businesses"],
    "audience": "Job seekers, students and early-career professionals in India; businesses that want custom AI agents",
    "tone": "Plain, direct and reassuring. Short sentences. Stresses user control. No hype.",
    "colors": ["#1E1B4B", "#F59E0B", "#FFFFFF"],
    "banned_words": ["guaranteed", "revolutionary", "best-in-class", "100%"],
    "hashtags": ["#BrihatLabs", "#AIAgents", "#JobSearch", "#CareerTips", "#MadeInIndia"],
    "location": "Bengaluru, Karnataka, India",
    "contact": "info@brihatlabs.com",
    "source": "website snapshot 2026-12-08 (reviewed)",
}

DEMO_USERS = [
    ("aditya@gmail.com", "Aditya (Admin)", "ADMIN"),
    ("manager@tara.demo", "Meera (Marketing manager)", "MARKETING_MANAGER"),
    ("creator@tara.demo", "Kiran (Content creator)", "CONTENT_CREATOR"),
    ("approver@tara.demo", "Ravi (Approver)", "APPROVER"),
]


def _user(conn, email: str) -> User:
    r = db.one(conn, "SELECT id, email, name, role FROM users WHERE email = ?", (email,))
    return User(r["id"], r["email"], r["name"], r["role"])


def seed(password: str, with_content: bool = True, log=print) -> None:
    with db.connect() as conn:
        owner_row = db.one(conn, "SELECT id, email, name, role FROM users WHERE role = 'OWNER'")
        if not owner_row:
            raise SystemExit("Create the owner first: python cli.py create-owner")
        owner = User(owner_row["id"], owner_row["email"], owner_row["name"], owner_row["role"])
        for email, name, role in DEMO_USERS:
            if not db.one(conn, "SELECT id FROM users WHERE email = ?", (email,)):
                uid = _create_user(conn, email, name, role, password)
                audit(conn, owner.id, "user.create", "user", uid, {"email": email, "role": role, "seed": True})
                log(f"  user {email} ({role})")
        admin, manager, creator, approver = (_user(conn, e) for e, _, _ in DEMO_USERS)
    brand.save_profile(owner, BRIHAT_PROFILE, reviewed=True)
    log("  brand profile: BrihatLabs (reviewed)")
    if not with_content:
        return
    today = date.today()
    month = f"{today.year + (today.month == 12)}-{(today.month % 12) + 1:02d}"
    pid = planner.plan_month(manager, month, goals="Grow MirroResume sign-ups and mocknowai trials")
    items = planner.plan_items(pid)
    log(f"  plan {month}: {len(items)} items")
    chosen = [i for i in items if i["format"] == "image"][:3] + [i for i in items if i["format"] == "reel"][:1]
    for it in chosen:
        creative.create_draft(creator, it["id"])
        review.submit_for_review(creator, it["id"])
    log(f"  drafts created and submitted: {len(chosen)}")
    # Approve the first, edit-then-approve the second, skip the reel, leave the third in review.
    first, second = chosen[0], chosen[1]
    review.approve(approver, first["id"], review.get_item(first["id"])["current_version_id"], "Looks good")
    cur = review.get_item(second["id"])["current"]
    short = cur["caption"].split("\n")[0] + " " + cur["caption"].split("\n")[-1]
    review.edit(approver, second["id"], short.replace("✨", "").strip(), cur["hashtags"][:3], "Shorter, no emoji")
    review.approve(owner, second["id"], review.get_item(second["id"])["current_version_id"], "Approved after edit")
    if len(chosen) > 3:
        review.skip(approver, chosen[3]["id"], "Reel feels too generic this week")
    log("  reviews: 1 approved, 1 edited + approved, 1 skipped, 1 waiting")
    # Schedule + dry-run publish the first, schedule the second for later.
    sids = publishing.schedule(admin, first["id"], ["instagram", "facebook"], datetime.now() - timedelta(minutes=1))
    publishing.run_due()
    for sid in sids:
        publishing.publish_now(admin, sid)
    publishing.schedule(admin, second["id"], ["linkedin"],
                        datetime.combine(date.fromisoformat(second["date"]), datetime.min.time()).replace(hour=10))
    log("  published 1 post (dry-run) to Instagram + Facebook; 1 scheduled on LinkedIn")
    ad_id = ads.draft_ad(manager, first["id"])
    ads.create_paused(admin, ad_id)
    ads.activate(owner, ad_id)
    log(f"  ad #{ad_id}: drafted -> created paused (dry-run) -> activated by owner")
    analytics.refresh(owner)
    log("  analytics refreshed (simulated) and learning loop updated")
