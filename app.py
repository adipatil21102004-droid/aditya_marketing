"""Aditya - AI digital marketing assistant (Streamlit UI).

Run: streamlit run app.py
"""
from __future__ import annotations

from datetime import date, datetime, time, timedelta
from pathlib import Path

import pandas as pd
import streamlit as st

from tara import db
from tara.ai import router
from tara.config import get_settings
from tara.integrations import tokens
from tara.security import (ROLE_LABELS, ROLES, AuthError, PermissionDenied, audit_entries, create_user, list_users,
                           login, logout, set_user_active, user_from_session)
from tara.services import (ads, analytics, brand, chat, creative, festivals, learning, planner, publishing, review)

st.set_page_config(page_title="Aditya - Marketing Assistant", page_icon="✨", layout="wide")
db.init_db()

STATUS_BADGE = {"planned": "⚪ planned", "draft": "📝 draft", "in_review": "🟡 in review", "approved": "✅ approved",
                "skipped": "🗄️ archived", "scheduled": "🕒 scheduled", "published": "🚀 published", "failed": "❌ failed"}

st.markdown("""
<style>
.block-container {padding-top: 1.6rem;}
.tara-step {border:1px solid #e5e7eb;border-radius:10px;padding:10px 12px;margin-bottom:6px;background:#fafafa}
.tara-step b {color:#1E1B4B}
.tara-pill {display:inline-block;padding:2px 10px;border-radius:999px;font-size:12px;margin-right:6px;
            background:#EEF2FF;color:#1E1B4B;border:1px solid #c7d2fe}
.tara-pill.warn {background:#FEF3C7;border-color:#FCD34D;color:#92400E}
</style>""", unsafe_allow_html=True)


def run(fn, *args, ok: str | None = None, **kwargs):
    """Call a service, show friendly errors, return result or None."""
    try:
        out = fn(*args, **kwargs)
        if ok:
            st.toast(ok, icon="✅")
        return True if out is None else out
    except (PermissionDenied, AuthError) as exc:
        st.error(f"Not allowed: {exc}")
    except Exception as exc:  # noqa: BLE001
        st.error(str(exc))
    return None


def show_media(v: dict | None, width: int = 320) -> None:
    if not v:
        return
    if v.get("video_path") and Path(v["video_path"]).exists():
        try:
            st.video(v["video_path"], width=min(width, 300))
        except TypeError:  # older Streamlit without width
            st.video(v["video_path"])
    elif v.get("image_path") and Path(v["image_path"]).exists():
        st.image(v["image_path"], width=width)


# ------------------------------------------------------------------ auth
def login_screen() -> None:
    c1, c2, c3 = st.columns([1, 1.2, 1])
    with c2:
        st.markdown("## ✨ Aditya")
        st.caption("AI digital marketing assistant · approval-first · nothing publishes without your OK")
        with st.form("login"):
            email = st.text_input("Email")
            pw = st.text_input("Password", type="password")
            if st.form_submit_button("Log in", type="primary", use_container_width=True):
                try:
                    _, token = login(email, pw)
                    st.session_state["token"] = token
                    st.rerun()
                except AuthError as exc:
                    st.error(str(exc))
        with db.connect() as conn:
            has_owner = db.one(conn, "SELECT id FROM users WHERE role='OWNER'")
        if not has_owner:
            st.info("No owner account yet. Create one from a terminal:\n\n`python cli.py create-owner`")


user = user_from_session(st.session_state.get("token"))
if not user:
    login_screen()
    st.stop()

settings = get_settings()

# ------------------------------------------------------------------ sidebar
PAGES = ["Workflow", "Ask Aditya", "Brand", "Planner", "Drafts & review", "Schedule & publish", "Ads & leads",
         "Analytics", "Admin"]
with st.sidebar:
    st.markdown("### ✨ Aditya")
    st.write(f"**{user.name}**  \n{ROLE_LABELS[user.role]} · {user.email}")
    page = st.radio("Go to", PAGES, label_visibility="collapsed", key="page")
    st.divider()
    text_p = router.available_text_providers() or ["offline templates"]
    img_p = router.available_image_providers() or ["offline Pillow"]
    st.caption(f"AI text: {' → '.join(text_p)}")
    st.caption(f"AI images: {' → '.join(img_p)}")
    st.caption(f"Publishing: **{settings.publish_mode}** · Auto-publish: **{'ON' if settings.auto_publish else 'OFF'}**")
    st.caption(f"Ads: **{settings.ads_mode}** (always created paused)")
    if st.button("Log out", use_container_width=True):
        logout(st.session_state.pop("token", None))
        st.rerun()


# ------------------------------------------------------------------ pages
def page_workflow() -> None:
    st.title("Workflow")
    st.caption("The 11-step Aditya loop. Counts are live from the database.")
    p = brand.get_profile()
    with db.connect() as conn:
        c = {r["status"]: r["n"] for r in db.rows(conn, "SELECT status, COUNT(*) n FROM content_items GROUP BY status")}
        n_plans = conn.execute("SELECT COUNT(*) FROM content_plans").fetchone()[0]
        n_sched = conn.execute("SELECT COUNT(*) FROM schedules WHERE status IN ('pending','ready')").fetchone()[0]
        n_pub = conn.execute("SELECT COUNT(*) FROM publish_log WHERE status='published'").fetchone()[0]
        n_ads = {r["status"]: r["n"] for r in db.rows(conn, "SELECT status, COUNT(*) n FROM ad_campaigns GROUP BY status")}
        n_leads = conn.execute("SELECT COUNT(*) FROM leads").fetchone()[0]
        n_prefs = conn.execute("SELECT COUNT(*) FROM owner_preferences").fetchone()[0]
        n_audit = conn.execute("SELECT COUNT(*) FROM audit_log").fetchone()[0]
    t = analytics.totals()
    steps = [
        ("1. Login - role checked", f"You are {ROLE_LABELS[user.role]}"),
        ("2. Brand setup from website link", (f"{p['name']} · {'reviewed' if p['reviewed'] else 'DRAFT - review it'}"
                                             if p else "Not set up")),
        ("3. Ask Aditya - chat or voice", "Text always; voice needs a Gemini/OpenAI key"),
        ("4. Plan - brand + festivals + past results", f"{n_plans} plan(s) · {c.get('planned', 0)} planned items"),
        ("5. Create drafts - image, reel, caption", f"{c.get('draft', 0)} drafts · AI: {' → '.join(text_p)}"),
        ("6. Owner review", f"{c.get('in_review', 0)} waiting · {c.get('skipped', 0)} archived"),
        ("7. Approved version locked + audit log", f"{c.get('approved', 0)} approved · {n_audit} audit entries"),
        ("8a. Schedule post - Owner/Admin", f"{n_sched} scheduled/ready"),
        ("8b. Create Meta ad - paused", f"{n_ads.get('paused', 0)} paused · {n_ads.get('draft', 0)} draft"),
        ("9. Publish / owner activates ad", f"{n_pub} published ({settings.publish_mode}) · "
                                            f"{n_ads.get('active', 0)} active ads · {n_leads} leads"),
        ("10. Analytics report", f"reach {t['reach']:,} · eng {t['eng_rate']:.1%}"
                                 + (" (simulated)" if t["sim"] else "")),
        ("11. Learn from results and edits", f"{n_prefs} signals feeding the next plan"),
    ]
    left, right = st.columns([1.2, 1])
    with left:
        for title, detail in steps:
            st.markdown(f"<div class='tara-step'><b>{title}</b><br><span style='color:#555'>{detail}</span></div>",
                        unsafe_allow_html=True)
    with right:
        st.subheader("Needs you")
        if user.can("review.decide"):
            st.write(f"🟡 {c.get('in_review', 0)} draft(s) waiting for review")
        if user.can("publish"):
            ready = [s for s in publishing.list_schedules(("ready",))]
            st.write(f"🕒 {len(ready)} post(s) ready to publish (auto-publish is off)")
        if user.can("ads.activate"):
            st.write(f"⏸️ {n_ads.get('paused', 0)} paused ad(s) waiting for owner activation")
        st.subheader("Upcoming festivals")
        for f in festivals.upcoming(days=60)[:8]:
            st.write(f"📅 {f['date']} · {f['name']}")
        st.subheader("Rules Aditya follows")
        st.markdown("- Only drafts are created by AI\n- Only the exact approved version can be scheduled or "
                    "used in an ad\n- No self-approval\n- Auto-publish off, ads created paused, only the Owner "
                    "activates\n- Official APIs only; dry-run until you switch to live")


def page_chat() -> None:
    st.title("Ask Aditya")
    st.caption("Type or record a voice note. Every request creates drafts only.")
    for m in chat.history(user):
        with st.chat_message("user" if m["role"] == "user" else "assistant", avatar=None if m["role"] == "user" else "✨"):
            st.markdown(m["text"])
            if m.get("media"):
                show_media(db.loads(m["media"], {}), 260)
    with st.expander("🎙️ Voice note"):
        audio = st.audio_input("Record your request")
        if audio is not None and st.button("Send voice note"):
            try:
                text = chat.transcribe(audio.getvalue(), audio.type or "audio/wav")
                st.session_state["pending_chat"] = text
                st.rerun()
            except RuntimeError as exc:
                st.warning(str(exc))
    cols = st.columns(4)
    for col, q in zip(cols, ["Plan next month", "Make a Republic Day campaign", "Make a post about MirroResume",
                             "Show report"]):
        if col.button(q, use_container_width=True):
            st.session_state["pending_chat"] = q
            st.rerun()
    prompt = st.chat_input("Ask Aditya… e.g. 'make a reel about mocknowai'") or st.session_state.pop("pending_chat", None)
    if prompt:
        with st.spinner("Aditya is working…"):
            chat.handle(user, prompt)
        st.rerun()


def page_brand() -> None:
    st.title("Brand")
    p = brand.get_profile()
    can_edit = user.can("brand.edit")
    with st.expander("Set up from a website link", expanded=p is None):
        url = st.text_input("Website", value=(p or {}).get("website") or "https://www.brihatlabs.com/")
        if st.button("Scan website", disabled=not can_edit, type="primary"):
            with st.spinner("Reading the website…"):
                if run(brand.setup_from_link, user, url, ok="Brand draft created. Review it below."):
                    st.rerun()
        st.caption("Uses requests + BeautifulSoup and the AI router. The result is a draft until you save it as reviewed.")
    if not p:
        st.info("No brand yet.")
        return
    if not p["reviewed"]:
        st.warning("This profile is a draft from the website scan. Check it and press **Save as reviewed**.")
    with st.form("brand"):
        c1, c2 = st.columns(2)
        name = c1.text_input("Name", p["name"])
        tagline = c2.text_input("Tagline", p.get("tagline") or "")
        desc = st.text_area("Description", p.get("description") or "", height=80)
        products = st.text_area("Products (one per line)", "\n".join(p["products"]), height=100)
        audience = st.text_input("Audience", p.get("audience") or "")
        tone = st.text_input("Tone of voice", p.get("tone") or "")
        c3, c4, c5 = st.columns(3)
        colors = c3.text_input("Colours (hex, comma separated)", ", ".join(p["colors"]))
        hashtags = c4.text_input("Brand hashtags", " ".join(p["hashtags"]))
        banned = c5.text_input("Banned words", ", ".join(p["banned_words"]))
        c6, c7 = st.columns(2)
        location = c6.text_input("Location", p.get("location") or "")
        contact = c7.text_input("Contact", p.get("contact") or "")
        logo = st.file_uploader("Logo (PNG)", type=["png"])
        if st.form_submit_button("Save as reviewed", type="primary", disabled=not can_edit):
            logo_path = None
            if logo:
                d = settings.media_dir / "brand"; d.mkdir(parents=True, exist_ok=True)
                logo_path = str(d / "logo.png"); Path(logo_path).write_bytes(logo.getvalue())
            prof = {"name": name, "website": p.get("website"), "tagline": tagline, "description": desc,
                    "products": [x.strip() for x in products.splitlines() if x.strip()], "audience": audience,
                    "tone": tone, "colors": [x.strip() for x in colors.split(",") if x.strip()],
                    "hashtags": [x for x in hashtags.split() if x], "logo_path": logo_path,
                    "banned_words": [x.strip() for x in banned.split(",") if x.strip()], "location": location,
                    "contact": contact, "source": p.get("source")}
            if run(brand.save_profile, user, prof, True, ok="Brand saved"):
                st.rerun()
    st.caption(f"Source: {p.get('source')} · updated {p['updated_at']}")
    sw = st.columns(len(p["colors"]) or 1)
    for col, c in zip(sw, p["colors"]):
        col.markdown(f"<div style='background:{c};height:36px;border-radius:8px;border:1px solid #ddd'></div>"
                     f"<small>{c}</small>", unsafe_allow_html=True)


def page_planner() -> None:
    st.title("Planner")
    today = date.today()
    nxt = date(today.year + (today.month == 12), today.month % 12 + 1, 1)
    c1, c2, c3, c4 = st.columns([1, 2, 1, 1])
    month = c1.text_input("Month", f"{nxt:%Y-%m}")
    goals = c2.text_input("Goals", "Grow sign-ups and trials")
    ppw = c3.selectbox("Posts / week", [2, 3, 4, 5], index=1)
    c4.write(""); c4.write("")
    if c4.button("Plan month", type="primary", disabled=not user.can("plan.create")):
        with st.spinner("Planning with brand + festivals + past results…"):
            if run(planner.plan_month, user, month, goals, ppw, ok="Plan created"):
                st.rerun()
    with st.expander(f"Festivals and days in {month}"):
        try:
            st.dataframe(pd.DataFrame(festivals.for_month(month)), hide_index=True, use_container_width=True)
        except Exception:  # noqa: BLE001
            st.write("Enter a month like 2027-01.")
    with st.expander("What the planner learned (step 11)"):
        st.markdown(learning.preferences_text())
        st.write("Format weights:", {k: round(v, 2) for k, v in learning.format_weights().items()})
    plans = planner.list_plans()
    if not plans:
        st.info("No plans yet.")
        return
    labels = {f"#{p['id']} · {p['month']} · {p['items']} items · {p['goals'] or ''}"[:90]: p["id"] for p in plans}
    pid = labels[st.selectbox("Plan", list(labels))]
    plan = next(p for p in plans if p["id"] == pid)
    st.caption(f"{plan['summary']} (made by {plan['provider']})")
    items = planner.plan_items(pid)
    pending = [i for i in items if i["status"] == "planned"]
    b1, b2 = st.columns([1, 3])
    n = b1.number_input("Drafts to create", 1, max(1, len(pending)), min(3, max(1, len(pending))))
    if b2.button(f"Create drafts for next {n} planned items", disabled=not (user.can("draft.create") and pending)):
        bar = st.progress(0.0)
        for k, it in enumerate(pending[:n]):
            run(creative.create_draft, user, it["id"])
            bar.progress((k + 1) / n)
        st.rerun()
    df = pd.DataFrame([{"#": i["id"], "Date": i["date"], "Platform": i["platform"], "Format": i["format"],
                        "Theme": i["theme"], "Festival": i["festival"] or "", "Idea": i["idea"],
                        "Status": STATUS_BADGE[i["status"]]} for i in items])
    st.dataframe(df, hide_index=True, use_container_width=True, height=min(600, 38 + 35 * len(df)))


def _item_card(it: dict) -> None:
    item = review.get_item(it["id"])
    cur = item["current"]
    with st.container(border=True):
        c1, c2 = st.columns([1, 1.6])
        with c1:
            show_media(cur, 300)
        with c2:
            st.markdown(f"**#{item['id']} · {item['date']} · {item['platform']} {item['format']}** · "
                        f"{STATUS_BADGE[item['status']]}")
            st.caption(f"{item['theme']}{' · ' + item['festival'] if item['festival'] else ''} · v{cur['version_no']} "
                       f"by {cur['author']} · {cur['provider']}")
            st.write(cur["caption"])
            st.write(" ".join(cur["hashtags"]))
            if cur.get("script"):
                st.caption("Reel script: " + cur["script"].replace("\n", " / "))
            a1, a2, a3, a4 = st.columns(4)
            if item["status"] == "draft" and user.can("review.submit"):
                if a1.button("Submit for review", key=f"sub{item['id']}", type="primary"):
                    run(review.submit_for_review, user, item["id"], ok="Submitted"); st.rerun()
                if a2.button("Regenerate", key=f"regen{item['id']}"):
                    run(creative.create_draft, user, item["id"], ok="New version created"); st.rerun()
            if item["status"] == "in_review" and user.can("review.decide"):
                own = cur["created_by"] == user.id
                if a1.button(f"Approve v{cur['version_no']}", key=f"ap{item['id']}", type="primary", disabled=own,
                             help="You created this version; another approver must approve it." if own else None):
                    run(review.approve, user, item["id"], cur["id"], ok=f"Approved v{cur['version_no']}"); st.rerun()
                reason = a3.text_input("Skip reason", key=f"why{item['id']}", label_visibility="collapsed",
                                       placeholder="Skip reason")
                if a2.button("Skip", key=f"skip{item['id']}"):
                    run(review.skip, user, item["id"], reason, ok="Archived"); st.rerun()
            if item["status"] in {"draft", "in_review"} and user.can("draft.edit"):
                with st.expander("Edit (creates a new version)"):
                    cap = st.text_area("Caption", cur["caption"], key=f"cap{item['id']}", height=140)
                    tags = st.text_input("Hashtags", " ".join(cur["hashtags"]), key=f"tag{item['id']}")
                    note = st.text_input("What did you change?", key=f"note{item['id']}")
                    if st.button("Save new version", key=f"save{item['id']}"):
                        run(review.edit, user, item["id"], cap, tags.split(), note, ok="New version saved"); st.rerun()
            if len(item["versions"]) > 1 or item["approvals"]:
                with st.expander(f"History ({len(item['versions'])} versions)"):
                    for v in item["versions"]:
                        st.caption(f"v{v['version_no']} · {v['author']} · {v['created_at']} · {v['note']} · "
                                   f"hash {v['content_hash'][:10]}")
                    for a in item["approvals"]:
                        st.caption(f"→ {a['decision']} v-id {a['version_id']} by {a['reviewer']} · {a['ts']} · "
                                   f"{a['comment'] or ''}")


def page_drafts() -> None:
    st.title("Drafts & review")
    tabs = st.tabs(["🟡 In review", "📝 Drafts", "✅ Approved", "🗄️ Archived"])
    for tab, status in zip(tabs, ["in_review", "draft", "approved", "skipped"]):
        with tab:
            items = review.list_items(status)
            if not items:
                st.caption("Nothing here.")
            for it in items:
                _item_card(it)


def page_schedule() -> None:
    st.title("Schedule & publish")
    st.caption(f"Publish mode **{settings.publish_mode}** · auto-publish **{'ON' if settings.auto_publish else 'OFF'}**. "
               "Only Owner/Admin can schedule or publish, and only the exact approved version.")
    approved = review.list_items("approved")
    st.subheader("Approved, not scheduled")
    if not approved:
        st.caption("Nothing approved yet.")
    for it in approved:
        with st.container(border=True):
            c1, c2 = st.columns([1, 2])
            with c1:
                show_media(it, 200)
            with c2:
                st.markdown(f"**#{it['id']} · {it['theme']}** · approved v{it['version_no']}")
                st.write(it["caption"][:240])
                d = st.date_input("Date", max(date.today(), date.fromisoformat(it["date"])), key=f"d{it['id']}")
                t = st.time_input("Time", time(10, 0), key=f"t{it['id']}")
                plats = st.multiselect("Platforms", publishing.PLATFORMS, default=[it["platform"]], key=f"p{it['id']}")
                if st.button("Schedule", key=f"s{it['id']}", type="primary", disabled=not user.can("schedule.manage")):
                    run(publishing.schedule, user, it["id"], plats, datetime.combine(d, t), ok="Scheduled"); st.rerun()
    st.subheader("Scheduled")
    c1, c2 = st.columns([1, 3])
    if c1.button("Run scheduler now", disabled=not user.can("publish")):
        st.write(publishing.run_due())
    c2.caption("In production run `python cli.py scheduler`. With auto-publish off, due posts become **ready** and wait.")
    for s in publishing.list_schedules(("pending", "ready", "failed")):
        with st.container(border=True):
            a, b, c, d = st.columns([3, 1, 1, 1])
            a.markdown(f"**{s['platform']}** · #{s['item_id']} {s['theme']} · v{s['version_no']} · "
                       f"{s['run_at']} UTC · `{s['status']}`")
            if b.button("Publish now", key=f"pn{s['id']}", type="primary", disabled=not user.can("publish")):
                out = run(publishing.publish_now, user, s["id"])
                if out:
                    (st.success if out["status"] == "published" else st.error)(f"{out['status']}: {out['note']}")
                st.rerun()
            if c.button("Cancel", key=f"cx{s['id']}", disabled=not user.can("schedule.manage")):
                run(publishing.cancel, user, s["id"], ok="Cancelled"); st.rerun()
    st.subheader("Publish log")
    log = publishing.publish_log()
    if log:
        st.dataframe(pd.DataFrame(log)[["ts", "platform", "mode", "status", "external_id", "item_id", "version_id",
                                        "by_user", "response"]], hide_index=True, use_container_width=True)


def page_ads() -> None:
    st.title("Ads & leads")
    st.caption("Click-to-WhatsApp ads via the Meta Marketing API. Created **paused**; only the **Owner** activates. "
               f"Mode: **{settings.ads_mode}**. Daily budget cap INR {ads.max_daily_budget()}.")
    approved = review.list_items(statuses=("approved", "scheduled", "published"))
    if approved and user.can("ads.draft"):
        opts = {f"#{i['id']} {i['theme']} ({i['status']})": i["id"] for i in approved}
        c1, c2 = st.columns([3, 1])
        pick = c1.selectbox("Make an ad from approved post", list(opts))
        c2.write(""); c2.write("")
        if c2.button("Draft ad with Aditya", type="primary"):
            run(ads.draft_ad, user, opts[pick], ok="Ad drafted"); st.rerun()
    for ad in ads.list_ads():
        aud = db.loads(ad["audience"], {})
        with st.container(border=True):
            c1, c2 = st.columns([1, 2.4])
            with c1:
                if ad["image_path"] and Path(ad["image_path"]).exists():
                    st.image(ad["image_path"], width=200)
            with c2:
                st.markdown(f"**Ad #{ad['id']} · {ad['name']}** · `{ad['status']}` · {ad['mode'] or 'not created'}")
                st.caption(f"Post #{ad['item_id']} v{ad['version_no']} · INR {ad['daily_budget_inr']}/day for "
                           f"{ad['duration_days']} days · age {aud.get('age_min')}-{aud.get('age_max')} · "
                           f"{', '.join(aud.get('countries', []))} · {aud.get('interests_hint', '')}")
                st.write(f"**{ad['headline']}** — {ad['primary_text']}")
                if ad["meta_campaign_id"]:
                    st.caption(f"Meta IDs: campaign {ad['meta_campaign_id']} · ad set {ad['meta_adset_id']} · "
                               f"ad {ad['meta_ad_id']}")
                if ad["last_error"]:
                    st.error(ad["last_error"])
                b1, b2, b3 = st.columns(3)
                if ad["status"] == "draft":
                    with st.expander("Edit draft"):
                        bud = st.number_input("Daily budget INR", 100, ads.max_daily_budget(), ad["daily_budget_inr"],
                                              key=f"bud{ad['id']}")
                        amin, amax = st.slider("Age", 18, 65, (int(aud.get("age_min", 18)), int(aud.get("age_max", 45))),
                                               key=f"age{ad['id']}")
                        pt = st.text_area("Primary text", ad["primary_text"], key=f"pt{ad['id']}")
                        hl = st.text_input("Headline", ad["headline"], key=f"hl{ad['id']}")
                        if st.button("Save", key=f"sv{ad['id']}"):
                            run(ads.update_draft, user, ad["id"], bud, pt, hl, amin, amax, ok="Saved"); st.rerun()
                if ad["status"] in {"draft", "failed"} and b1.button("Create on Meta (paused)", key=f"cp{ad['id']}",
                                                                     disabled=not user.can("ads.create_paused")):
                    run(ads.create_paused, user, ad["id"], ok="Created paused"); st.rerun()
                if ad["status"] == "paused" and b2.button("Activate (Owner)", key=f"ac{ad['id']}", type="primary",
                                                          disabled=not user.can("ads.activate")):
                    run(ads.activate, user, ad["id"], ok="Ad is live"); st.rerun()
                if ad["status"] == "active" and b3.button("Pause", key=f"pa{ad['id']}",
                                                          disabled=not user.can("ads.create_paused")):
                    run(ads.pause, user, ad["id"], ok="Paused"); st.rerun()
    if user.can("leads.view"):
        st.subheader("Leads")
        st.caption("From click-to-WhatsApp ads (WhatsApp Cloud API webhook: `python cli.py webhook`). "
                   "Aditya records leads only and never replies.")
        leads = analytics.list_leads(user)
        if leads:
            df = pd.DataFrame(leads)[["created_at", "name", "phone", "message", "campaign", "source", "simulated"]]
            st.dataframe(df, hide_index=True, use_container_width=True)
        else:
            st.caption("No leads yet.")


def page_analytics() -> None:
    st.title("Analytics")
    if not user.can("analytics.view"):
        st.warning("Your role cannot view analytics."); return
    if st.button("Refresh analytics", type="primary", disabled=not user.can("analytics.refresh")):
        st.write(run(analytics.refresh, user, ok="Refreshed"))
    t = analytics.totals()
    if t["sim"]:
        st.info("These numbers are SIMULATED (dry-run mode). In live mode they come from the Graph and Marketing APIs.")
    m = st.columns(5)
    m[0].metric("Posts measured", t["posts"]); m[1].metric("Reach", f"{t['reach']:,}")
    m[2].metric("Engagement rate", f"{t['eng_rate']:.1%}"); m[3].metric("Ad spend", f"₹{t['ad_spend']:,.0f}")
    m[4].metric("Leads", t["leads"])
    c1, c2 = st.columns(2)
    with c1:
        st.subheader("By format")
        df = pd.DataFrame(analytics.by_dimension("format"))
        if not df.empty:
            st.bar_chart(df.set_index("format")["eng_rate"])
    with c2:
        st.subheader("By platform")
        df = pd.DataFrame(analytics.by_dimension("platform"))
        if not df.empty:
            st.bar_chart(df.set_index("platform")["eng_rate"])
    st.subheader("Weekly report")
    st.markdown(analytics.weekly_report())
    st.subheader("Learning loop: what feeds the next plan")
    st.markdown(learning.preferences_text())


def page_admin() -> None:
    st.title("Admin")
    tabs = st.tabs(["Users", "Connections", "Audit log", "AI usage"])
    with tabs[0]:
        if not user.can("users.manage"):
            st.caption("Owner/Admin only.")
        else:
            st.dataframe(pd.DataFrame(list_users(user)), hide_index=True, use_container_width=True)
            with st.form("newuser"):
                c1, c2, c3 = st.columns(3)
                email = c1.text_input("Email"); name = c2.text_input("Name")
                role = c3.selectbox("Role", [r for r in ROLES if r != "OWNER"], format_func=ROLE_LABELS.get)
                pw = st.text_input("Temporary password (12+ chars, letters + numbers)", type="password")
                if st.form_submit_button("Add user"):
                    run(create_user, user, email, name, role, pw, ok="User added"); st.rerun()
            users = [u for u in list_users(user) if u["role"] != "OWNER" and u["id"] != user.id]
            if users:
                pick = st.selectbox("User", users, format_func=lambda u: f"{u['email']} ({u['role']})")
                if st.button("Deactivate" if pick["is_active"] else "Reactivate"):
                    run(set_user_active, user, pick["id"], not pick["is_active"], ok="Updated"); st.rerun()
    with tabs[1]:
        st.write("Connected:", tokens.status())
        st.caption("Tokens come from .env, or the Owner can paste them here (encrypted with TOKEN_ENCRYPTION_KEY).")
        if user.can("connections.manage"):
            plat = st.selectbox("Platform", list(tokens.ENV_FALLBACK))
            tok = st.text_input("Access token", type="password")
            if st.button("Save token") and tok:
                run(tokens.save_token, user, plat, tok, ok="Saved (encrypted)")
    with tabs[2]:
        if user.can("audit.view"):
            st.dataframe(pd.DataFrame(audit_entries(user)), hide_index=True, use_container_width=True, height=500)
        else:
            st.caption("Owner/Admin only.")
    with tabs[3]:
        st.dataframe(pd.DataFrame(router.usage_summary()), hide_index=True, use_container_width=True)
        st.caption("Cost column is a rough estimate for budgeting, not billing data.")


{"Workflow": page_workflow, "Ask Aditya": page_chat, "Brand": page_brand, "Planner": page_planner,
 "Drafts & review": page_drafts, "Schedule & publish": page_schedule, "Ads & leads": page_ads,
 "Analytics": page_analytics, "Admin": page_admin}[page]()
