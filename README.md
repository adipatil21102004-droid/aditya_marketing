# Aditya: AI digital marketing assistant (end-to-end prototype)

Aditya is the only AI assistant in this app. It plans, drafts and reports on marketing for one brand
(seeded with **BrihatLabs**, https://www.brihatlabs.com/). It never replies to customers and never
publishes anything that an approver has not approved, down to the exact version.

The app works with **no API keys**. Every AI provider and platform has a real client for its
official API, plus an offline or dry-run mode that is on by default:

| Part | With no keys (default) | With keys in `.env` |
|---|---|---|
| Text (plans, captions, ads) | Built-in templates | Gemini → OpenAI → Groq, with fallback |
| Images | Brand-coloured Pillow posters | Gemini Image → OpenAI gpt-image-1 → Stability |
| Reels | Slides + MoviePy MP4 (silent) | Same, plus an OpenAI TTS voiceover |
| Voice notes | Not available (type instead) | Gemini or OpenAI Whisper transcription |
| Publishing | Dry-run (simulated IDs) | `TARA_PUBLISH_MODE=live`: Meta Graph API (Instagram, Facebook), LinkedIn Posts API |
| Ads | Dry-run, created paused | `TARA_ADS_MODE=live`: Meta Marketing API, every object created PAUSED |
| Analytics | SIMULATED numbers, clearly labelled | Instagram insights + campaign insights |
| Leads | Simulated leads from dry-run ads | WhatsApp Business Cloud API webhook |

## The workflow (steps 1–11)

| Step | Where in the app | Code |
|---|---|---|
| 1. Login, role checked | Login screen; every action re-checks the role in the DB | `tara/security.py` |
| 2. Brand setup from website link | **Brand** → Scan website → review → *Save as reviewed* | `tara/services/brand.py` |
| 3. Ask Aditya (chat or voice) | **Ask Aditya** | `tara/services/chat.py` |
| 4. Plan: brand + festivals + past results | **Planner** → Plan month | `tara/services/planner.py`, `festivals.py` |
| 5. Create drafts (image, reel, caption, hashtags) via AI router | **Planner** → Create drafts, or chat | `tara/services/creative.py`, `tara/ai/router.py` |
| 6. Owner review: approve, edit, skip | **Drafts & review** | `tara/services/review.py` |
| 7. Approved version locked + audit log | Versions are immutable (DB triggers); approval stores version id + content hash | `review.py`, `db.py` |
| 8a. Schedule post (Owner/Admin) | **Schedule & publish** | `tara/services/publishing.py` |
| 8b. Create Meta ad, paused | **Ads & leads** → Draft ad → Create on Meta (paused) | `tara/services/ads.py` |
| 9. Publish to Instagram, Facebook, LinkedIn; owner activates ad; leads saved | **Schedule & publish**, **Ads & leads** | `publishing.py`, `ads.py`, `tara/integrations/` |
| 10. Analytics report | **Analytics**, or ask "show report" | `tara/services/analytics.py` |
| 11. Learn from results and edits → next plan | **Analytics** / **Planner** → "What the planner learned" | `tara/services/learning.py` |

## Rules built in

- Five roles: OWNER, ADMIN, MARKETING_MANAGER, CONTENT_CREATOR, APPROVER. Checked in the backend
  (`require()` in every service), always against the role stored in the database.
- Passwords hashed with argon2. No default owner and no default password: the owner is created
  from the command line. Login locks for 15 minutes after 5 failed attempts.
- No self-approval: nobody can approve a version they created.
- Only the **exact approved version** can be scheduled, published or used in an ad. Editing after
  approval creates a new version and sends it back to review. If an approved image file is changed
  on disk, publishing is refused.
- Auto-publish is **off**: when a scheduled time arrives the post becomes *ready* and an
  Owner/Admin presses *Publish now*. Set `TARA_AUTO_PUBLISH=true` to let the scheduler publish at the set time.
- Ads are always created **paused**. Only the **Owner** can activate. Daily budget is capped
  (`TARA_MAX_DAILY_AD_BUDGET_INR`, default 2000).
- Official APIs only. Secrets only in `.env` (see `.env.example`). Platform tokens pasted in the
  app are encrypted with `TOKEN_ENCRYPTION_KEY`.
- A new SQLite connection for every operation (WAL mode, busy timeout). No shared connection.
- Append-only audit log for logins, brand changes, plans, drafts, reviews, schedules, publishes, ads and analytics.

| Permission | Owner | Admin | Mkt manager | Creator | Approver |
|---|:-:|:-:|:-:|:-:|:-:|
| Edit brand, plan month | ✓ | ✓ | ✓ | | |
| Create drafts | ✓ | ✓ | ✓ | ✓ | |
| Approve / skip | ✓ | ✓ | | | ✓ |
| Schedule, publish | ✓ | ✓ | | | |
| Draft ad | ✓ | ✓ | ✓ | | |
| Create ad (paused) | ✓ | ✓ | | | |
| Activate ad | ✓ | | | | |
| Manage users / audit log | ✓ | ✓ | | | |
| Platform tokens | ✓ | | | | |

## Setup (Windows, macOS or Linux)

Needs Python 3.11 or newer.

```bash
cd tara_prototype
python -m venv .venv
# Windows:  .venv\Scripts\activate      macOS/Linux:  source .venv/bin/activate
pip install -r requirements.txt
copy .env.example .env        # macOS/Linux: cp .env.example .env
python cli.py create-owner    # asks for email, name and a password (12+ chars, letters and numbers)
python cli.py seed-demo       # optional: 4 demo users + BrihatLabs brand + a sample run of the whole loop
streamlit run app.py          # opens http://localhost:8501
```

Run the tests (all offline, no keys needed):

```bash
pytest
```

## Demo walkthrough (after `seed-demo`)

`seed-demo` asks for one password and gives it to these users:
`admin@tara.demo`, `manager@tara.demo`, `creator@tara.demo`, `approver@tara.demo`.
It plans next month, creates 4 drafts, approves one, edits and approves one (so Aditya learns
"shorter, fewer emojis"), skips the reel (so Aditya learns "fewer reels"), publishes one post in
dry-run, schedules one on LinkedIn, drafts an ad, creates it paused, activates it as Owner, and
refreshes simulated analytics.

Then try it yourself:

1. Log in as **manager@tara.demo** → **Ask Aditya** → "Make a Republic Day campaign", then
   "make drafts for the plan". Or "make a reel about mocknowai".
2. **Drafts & review** → open a draft → *Submit for review*.
3. Log in as **approver@tara.demo** → **Drafts & review** → edit the caption (new version), then
   notice you can't approve your own edit. Log in as the **Owner** and approve it.
4. Log in as **admin@tara.demo** → **Schedule & publish** → pick a time → *Schedule*. Press
   *Run scheduler now*: the post becomes **ready**, not published (auto-publish is off). Press *Publish now*.
5. **Ads & leads** → *Draft ad with Aditya* → *Create on Meta (paused)*. As admin, *Activate* is
   disabled. Log in as the **Owner** → *Activate*.
6. **Analytics** → *Refresh analytics* → read the weekly report and "what feeds the next plan".
7. **Planner** → plan the following month: the learned preferences change the format mix and captions.
8. **Admin** → users, audit log, AI usage per provider.

## Going live

1. Add AI keys (`GEMINI_API_KEY`, `OPENAI_API_KEY`, `GROQ_API_KEY`, `STABILITY_API_KEY`). The sidebar
   shows which providers are active, and **Admin → AI usage** logs every call and fallback.
2. Publishing: create a Meta app with Instagram and Pages permissions, put `META_ACCESS_TOKEN`,
   `META_IG_USER_ID`, `META_PAGE_ID`, `META_PAGE_ACCESS_TOKEN` in `.env`. Serve `data/media` at a
   public HTTPS URL and set `PUBLIC_MEDIA_BASE_URL` (Instagram downloads media from a URL). LinkedIn:
   `LINKEDIN_ACCESS_TOKEN` (w_organization_social) and `LINKEDIN_ORG_URN`. Then set
   `TARA_PUBLISH_MODE=live`. Approval rules stay the same.
3. Run the scheduler worker next to the app: `python cli.py scheduler`.
4. Ads: `META_AD_ACCOUNT_ID` (ads_management permission), then `TARA_ADS_MODE=live`. Ads are
   created as click-to-WhatsApp, paused.
5. Leads: `python cli.py webhook` (port 8787) behind HTTPS, with `WHATSAPP_VERIFY_TOKEN` and
   `WHATSAPP_APP_SECRET`. Point the WhatsApp Cloud API webhook at it. It records leads and never replies.

## Festival calendar

Fixed-date days (Republic Day, Independence Day, Gandhi Jayanti, Christmas, Teachers' Day, ...) are
built in for every year 2026–2050. Lunar festivals (Holi, Diwali, Eid, Raksha Bandhan, Ganesh
Chaturthi, ...) move every year; exact dates for **2026 and 2027** are built in. For 2028 onwards,
load dates from a CSV (`date,name,kind,region`) with `python cli.py import-festivals file.csv`, or
drop the file at `data/festivals_extra.csv`. Islamic festival dates depend on moon sighting.

## Notes and limits

- The seeded BrihatLabs profile is a snapshot of the website taken on 2026-12-08. The colours are
  placeholders because the site doesn't publish a palette: set real colours and upload the logo on
  the **Brand** page.
- Simulated analytics and leads are labelled SIMULATED everywhere they appear.
- Default model names are in `.env.example`; change them there if a provider renames a model.
- This is a single-brand prototype on SQLite. For multi-user production, move to Postgres, put the
  app behind HTTPS, and run the scheduler and webhook as services.

## Project layout

```
app.py                  Streamlit UI (9 pages)
cli.py                  create-owner, seed-demo, scheduler, webhook, import-festivals, gen-key
tara/config.py          settings from .env
tara/db.py              schema, per-request connections, immutability triggers
tara/security.py        users, roles, argon2, sessions, permissions, audit log
tara/ai/router.py       provider router with fallback + usage log
tara/ai/providers.py    Gemini, OpenAI, Groq, Stability REST clients (+ speech)
tara/services/          brand, festivals, planner, creative, review, publishing, ads, analytics, learning, chat
tara/integrations/      Meta Graph + Marketing API, LinkedIn, WhatsApp webhook, encrypted tokens
tara/demo.py            seed data
tests/                  41 offline tests
```
