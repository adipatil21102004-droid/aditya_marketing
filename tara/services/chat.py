"""Aditya chat (step 3): text or voice -> intent -> action. Every action makes DRAFTS only."""
from __future__ import annotations

import calendar
import re
from datetime import date

from .. import db
from ..ai import providers, router
from ..config import get_settings
from ..security import PermissionDenied, User, require
from . import ads, analytics, brand, creative, festivals, learning, planner, review

HELP = (
    "I'm Aditya, your marketing assistant. Try:\n"
    "- **Plan next month** or *plan January 2027*\n"
    "- **Make a Diwali campaign** (any upcoming festival)\n"
    "- **Make a post about MirroResume** / **make a reel about mocknowai**\n"
    "- **Make drafts for the plan**\n"
    "- **Run an ad** for the latest approved post (created paused)\n"
    "- **Show report** / **what have you learned?**\n\n"
    "I only create drafts. Nothing is published until an approver approves the exact version "
    "and an Owner/Admin schedules it."
)

MONTHS = {m.lower(): i for i, m in enumerate(calendar.month_name) if m}
MONTHS.update({m.lower(): i for i, m in enumerate(calendar.month_abbr) if m})


def detect_intent(text: str) -> str:
    t = text.lower()
    if re.search(r"\b(help|what can you do)\b", t):
        return "help"
    if re.search(r"\b(report|analytics|performance|results|how did)\b", t):
        return "show_report"
    if re.search(r"\b(learn|learned|learnt|preferences)\b", t):
        return "show_learning"
    if re.search(r"\b(ad|ads|boost|promote)\b", t):
        return "run_ad"
    if re.search(r"\bdrafts?\b.*\bplan\b|\bplan\b.*\bdrafts?\b", t):
        return "draft_plan"
    if re.search(r"\b(campaign|festive|festival)\b", t):
        return "festive_campaign"
    if re.search(r"\b(plan|calendar|schedule for)\b", t):
        return "plan_month"
    if re.search(r"\b(reel|video|short)\b", t):
        return "make_reel"
    if re.search(r"\b(post|poster|image|creative|caption|greeting)\b", t):
        return "make_post"
    return "general"


def _month_from(text: str, today: date | None = None) -> str:
    today = today or date.today()
    m = re.search(r"(20\d\d)-(\d\d)", text)
    if m:
        return f"{m.group(1)}-{m.group(2)}"
    t = text.lower()
    year_m = re.search(r"\b(20\d\d)\b", t)
    for word, num in sorted(MONTHS.items(), key=lambda kv: -len(kv[0])):
        if re.search(rf"\b{word}\b", t):
            year = int(year_m.group(1)) if year_m else (today.year if num >= today.month else today.year + 1)
            return f"{year}-{num:02d}"
    if "this month" in t:
        return f"{today:%Y-%m}"
    y, mo = (today.year + 1, 1) if today.month == 12 else (today.year, today.month + 1)
    return f"{y}-{mo:02d}"


def _topic(text: str) -> str:
    m = re.search(r"\b(?:about|for|on)\s+(.+)$", text, re.I)
    return (m.group(1) if m else text).strip(" .?!")[:200]


def _save(conn, user_id: int, role: str, text: str, intent: str | None = None, media: dict | None = None) -> None:
    conn.execute("INSERT INTO chat_messages (user_id, role, text, intent, media, ts) VALUES (?,?,?,?,?,?)",
                 (user_id, role, text, intent, db.dumps(media) if media else None, db.now_iso()))


def history(actor: User, limit: int = 50) -> list[dict]:
    with db.connect() as conn:
        rows = db.rows(conn, "SELECT * FROM chat_messages WHERE user_id = ? ORDER BY id DESC LIMIT ?",
                       (actor.id, limit))
    return list(reversed(rows))


def handle(actor: User, text: str) -> dict:
    actor = require(actor, "chat")
    text = (text or "").strip()
    if not text:
        return {"text": HELP, "intent": "help"}
    intent = detect_intent(text)
    out: dict = {"intent": intent}
    try:
        if intent == "help":
            out["text"] = HELP
        elif intent == "plan_month":
            month = _month_from(text)
            pid = planner.plan_month(actor, month, goals=text)
            items = planner.plan_items(pid)
            fests = [i["festival"] for i in items if i["festival"]]
            out["text"] = (f"I planned **{len(items)} posts for {month}**"
                           + (f", including {', '.join(dict.fromkeys(fests))}" if fests else "")
                           + ". They're on the **Planner** page as planned items. Say *make drafts for the plan* "
                             "and I'll create the first drafts for review.")
        elif intent == "festive_campaign":
            names = [f["name"] for f in festivals.upcoming(days=400)]
            target = next((n for n in names if any(w in text.lower() for w in re.findall(r"[a-z]{4,}", n.lower()))),
                          None)
            if not target:
                up = festivals.upcoming(days=60)
                out["text"] = ("Which festival? Coming up: " + ", ".join(f"{f['name']} ({f['date']})" for f in up[:8])
                               if up else "I couldn't find an upcoming festival in the calendar.")
            else:
                pid = planner.festive_campaign(actor, target)
                out["text"] = (f"Planned a 3-post **{target}** campaign (teaser reel, greeting post, LinkedIn "
                               f"follow-up). Say *make drafts for the plan* to create them.")
                out["plan_id"] = pid
        elif intent == "draft_plan":
            require(actor, "draft.create")
            plans = planner.list_plans()
            if not plans:
                out["text"] = "There's no plan yet. Say *plan next month* first."
            else:
                pending = [i for i in planner.plan_items(plans[0]["id"]) if i["status"] == "planned"][:3]
                made = []
                for it in pending:
                    creative.create_draft(actor, it["id"])
                    made.append(f"{it['date']} {it['platform']} {it['format']}: {it['theme']}")
                out["text"] = ("Created drafts:\n- " + "\n- ".join(made) +
                               "\n\nOpen **Drafts** to check them and submit for review."
                               if made else "All items in the latest plan already have drafts.")
        elif intent in {"make_post", "make_reel"}:
            fmt = "reel" if intent == "make_reel" else "image"
            topic = _topic(text)
            fest = next((f["name"] for f in festivals.upcoming(days=60)
                         if f["name"].split()[0].lower() in text.lower()), None)
            platform = "linkedin" if "linkedin" in text.lower() and fmt == "image" else \
                "facebook" if "facebook" in text.lower() else "instagram"
            iid = creative.create_item(actor, platform, fmt, topic,
                                       theme="Festival greeting" if fest else "Ad-hoc post", festival=fest)
            creative.create_draft(actor, iid)
            item = review.get_item(iid)
            cur = item["current"]
            out.update({"text": f"Here's a {fmt} draft for {platform} (item #{iid}, version 1). "
                                f"Edit it or submit it for review on the **Drafts** page.\n\n{cur['caption']}\n\n"
                                + " ".join(cur["hashtags"]),
                        "image": cur["image_path"], "video": cur["video_path"]})
        elif intent == "run_ad":
            approved = review.list_items(statuses=("approved", "scheduled", "published"))
            if not approved:
                out["text"] = "Ads are made from approved posts. Approve a post first."
            else:
                ad_id = ads.draft_ad(actor, approved[-1]["id"])
                out["text"] = (f"I drafted ad #{ad_id} (click-to-WhatsApp) from your latest approved post. "
                               "It's on the **Ads** page. An Owner/Admin creates it on Meta as PAUSED, and only "
                               "the Owner can activate it.")
        elif intent == "show_report":
            require(actor, "analytics.view")
            out["text"] = analytics.weekly_report()
        elif intent == "show_learning":
            out["text"] = "**What I've learned from your edits, skips and results:**\n" + learning.preferences_text()
        else:
            p = brand.get_profile()
            ctx = brand.brand_brief(p) if p else "No brand profile yet."
            res = router.text("chat.general", f"{ctx}\n\nOwner asks: {text}\nAnswer briefly as Aditya.",
                              offline=lambda: "I can plan, draft posts and reels, prepare paused ads and report "
                                              "results.\n\n" + HELP)
            out["text"] = res.text
    except PermissionDenied as exc:
        out["text"] = f"I can't do that for your role. {exc}"
    except Exception as exc:  # noqa: BLE001 - show any service error in chat
        out["text"] = f"I couldn't do that: {exc}"
    with db.connect() as conn:
        _save(conn, actor.id, "user", text, intent)
        media = {"image_path": out.get("image"), "video_path": out.get("video")} \
            if out.get("image") or out.get("video") else None
        _save(conn, actor.id, "assistant", out["text"], intent, media)
    return out


def transcribe(audio: bytes, mime: str = "audio/wav") -> str:
    """Voice note -> text via Gemini, then OpenAI Whisper. Needs one of those keys."""
    s = get_settings()
    errors = []
    if s.key_for("gemini"):
        try:
            return providers.transcribe_gemini(s, audio, mime)
        except providers.ProviderError as exc:
            errors.append(str(exc))
    if s.key_for("openai"):
        try:
            return providers.transcribe_openai(s, audio, mime)
        except providers.ProviderError as exc:
            errors.append(str(exc))
    raise RuntimeError("Voice notes need GEMINI_API_KEY or OPENAI_API_KEY in .env. "
                       + ("; ".join(errors) if errors else "Type your request instead for now."))
