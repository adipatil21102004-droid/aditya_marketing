"""Brand setup from a website link (step 2).

Fetch the page with requests + BeautifulSoup, pull out the title, meta
description, headings, colours and logo, then ask the AI router to turn it
into a structured brand profile (with a heuristic offline fallback). The
result is saved as a draft profile (reviewed = 0) that the owner reviews and
edits before planning uses it.
"""
from __future__ import annotations

import json
import re
from collections import Counter
from urllib.parse import urljoin, urlparse

import requests
from bs4 import BeautifulSoup

from .. import db
from ..ai import router
from ..config import get_settings
from ..security import User, audit, require

DEFAULT_COLORS = ["#1E1B4B", "#F59E0B", "#FFFFFF"]
USER_AGENT = "Aditya-BrandSetup/1.0 (+marketing assistant; respects robots.txt)"


class BrandError(Exception):
    pass


def _normalise_hex(h: str) -> str | None:
    h = h.strip().lower()
    if re.fullmatch(r"#[0-9a-f]{3}", h):
        h = "#" + "".join(c * 2 for c in h[1:])
    return h.upper() if re.fullmatch(r"#[0-9a-f]{6}", h) else None


def fetch_page(url: str) -> str:
    parsed = urlparse(url if "://" in url else f"https://{url}")
    if parsed.scheme not in {"http", "https"} or not parsed.netloc:
        raise BrandError("Enter a full website address, for example https://www.example.com")
    try:
        resp = requests.get(parsed.geturl(), timeout=get_settings().http_timeout,
                            headers={"User-Agent": USER_AGENT})
    except requests.RequestException as exc:
        raise BrandError(f"Could not reach the website: {exc.__class__.__name__}") from exc
    if resp.status_code >= 400:
        raise BrandError(f"The website answered with HTTP {resp.status_code}.")
    return resp.text


def extract_signals(html: str, base_url: str) -> dict:
    soup = BeautifulSoup(html, "html.parser")

    def meta(*names: str) -> str:
        for n in names:
            tag = soup.find("meta", attrs={"name": n}) or soup.find("meta", attrs={"property": n})
            if tag and tag.get("content"):
                return tag["content"].strip()
        return ""

    title = (soup.title.string or "").strip() if soup.title and soup.title.string else ""
    headings = [h.get_text(" ", strip=True) for h in soup.find_all(["h1", "h2", "h3"])][:25]
    for s in soup(["script", "style", "noscript"]):
        s.decompose()
    text = " ".join(soup.get_text(" ").split())[:6000]

    colors: Counter = Counter()
    for match in re.findall(r"#[0-9a-fA-F]{6}\b|#[0-9a-fA-F]{3}\b", html):
        norm = _normalise_hex(match)
        if norm and norm not in {"#FFFFFF", "#000000"}:
            colors[norm] += 1
    theme = _normalise_hex(meta("theme-color") or "")
    if theme and theme not in {"#FFFFFF", "#000000"}:
        colors[theme] += 100

    logo = meta("og:image")
    if not logo:
        icon = soup.find("link", rel=lambda v: v and "icon" in " ".join(v).lower())
        logo = icon.get("href", "") if icon else ""
    emails = sorted(set(re.findall(r"[\w.+-]+@[\w-]+\.[\w.]+", html)))[:3]
    return {
        "url": base_url,
        "title": title,
        "description": meta("description", "og:description"),
        "site_name": meta("og:site_name"),
        "headings": headings,
        "text": text,
        "colors": [c for c, _ in colors.most_common(5)],
        "logo_url": urljoin(base_url, logo) if logo else "",
        "emails": emails,
    }


def _offline_profile(sig: dict) -> dict:
    name = sig.get("site_name") or re.split(r"[|\-–:]", sig.get("title") or "")[0].strip() \
        or urlparse(sig["url"]).netloc.replace("www.", "").split(".")[0].title()
    heads = [h for h in sig.get("headings", []) if 3 < len(h) < 80]
    return {
        "name": name,
        "tagline": heads[0] if heads else "",
        "description": sig.get("description") or (sig.get("text") or "")[:300],
        "products": heads[1:6],
        "audience": "",
        "tone": "Plain, friendly and clear",
        "colors": sig.get("colors") or DEFAULT_COLORS,
        "hashtags": ["#" + re.sub(r"\W", "", name)] if name else [],
        "banned_words": [],
        "location": "",
        "contact": ", ".join(sig.get("emails", [])),
    }


def ai_profile(sig: dict) -> tuple[dict, str]:
    prompt = (
        "From this website content, extract a brand profile as JSON with keys: name, tagline, "
        "description (2 sentences), products (list of strings, include status like live/coming soon), "
        "audience, tone (how they write), colors (list of hex), hashtags (5 brand-safe hashtags), "
        "banned_words (words that would clash with the tone, e.g. hype), location, contact.\n\n"
        f"URL: {sig['url']}\nTITLE: {sig['title']}\nDESCRIPTION: {sig['description']}\n"
        f"HEADINGS: {json.dumps(sig['headings'])}\nCOLOURS FOUND: {sig['colors']}\nTEXT: {sig['text'][:4000]}"
    )
    res = router.text("brand.extract", prompt, want_json=True, validate=router.parse_json,
                      offline=lambda: json.dumps(_offline_profile(sig)))
    data = res.json()
    base = _offline_profile(sig)
    base.update({k: v for k, v in data.items() if v})
    base["colors"] = [c for c in (_normalise_hex(x) for x in base.get("colors") or []) if c] or DEFAULT_COLORS
    return base, res.provider


def setup_from_link(actor: User, url: str, html: str | None = None) -> dict:
    """Fetch (or use given HTML), extract, and save as an unreviewed draft profile."""
    actor = require(actor, "brand.edit")
    html = html if html is not None else fetch_page(url)
    sig = extract_signals(html, url if "://" in url else f"https://{url}")
    profile, provider = ai_profile(sig)
    profile["website"] = sig["url"]
    profile["source"] = f"website scrape ({provider})"
    save_profile(actor, profile, reviewed=False)
    return get_profile()


def save_profile(actor: User, profile: dict, reviewed: bool) -> None:
    actor = require(actor, "brand.edit")
    if not (profile.get("name") or "").strip():
        raise BrandError("Brand name is required.")
    vals = (
        profile["name"].strip(), profile.get("website", ""), profile.get("tagline", ""),
        profile.get("description", ""), db.dumps(list(profile.get("products") or [])),
        profile.get("audience", ""), profile.get("tone", ""),
        db.dumps([c for c in (_normalise_hex(x) for x in profile.get("colors") or []) if c] or DEFAULT_COLORS),
        profile.get("logo_path"), db.dumps(list(profile.get("banned_words") or [])),
        db.dumps(list(profile.get("hashtags") or [])), profile.get("location", ""),
        profile.get("contact", ""), profile.get("source", "manual"), 1 if reviewed else 0,
        actor.id, db.now_iso(),
    )
    with db.connect() as conn:
        conn.execute(
            "INSERT INTO brand_profile (id, name, website, tagline, description, products, audience, tone, "
            "colors, logo_path, banned_words, hashtags, location, contact, source, reviewed, updated_by, updated_at) "
            "VALUES (1,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?) ON CONFLICT(id) DO UPDATE SET "
            "name=excluded.name, website=excluded.website, tagline=excluded.tagline, "
            "description=excluded.description, products=excluded.products, audience=excluded.audience, "
            "tone=excluded.tone, colors=excluded.colors, logo_path=COALESCE(excluded.logo_path, brand_profile.logo_path), "
            "banned_words=excluded.banned_words, hashtags=excluded.hashtags, location=excluded.location, "
            "contact=excluded.contact, source=excluded.source, reviewed=excluded.reviewed, "
            "updated_by=excluded.updated_by, updated_at=excluded.updated_at",
            vals,
        )
        audit(conn, actor.id, "brand.reviewed" if reviewed else "brand.draft_saved", "brand", 1,
              {"name": profile["name"], "source": profile.get("source")})


def get_profile() -> dict | None:
    with db.connect() as conn:
        row = db.one(conn, "SELECT * FROM brand_profile WHERE id = 1")
    if not row:
        return None
    for key in ("products", "colors", "banned_words", "hashtags"):
        row[key] = db.loads(row[key], [])
    return row


def require_reviewed_profile() -> dict:
    p = get_profile()
    if not p:
        raise BrandError("Set up the brand first (Brand page).")
    if not p["reviewed"]:
        raise BrandError("The brand profile is a draft. Review and save it on the Brand page first.")
    return p


def brand_brief(p: dict) -> str:
    return (
        f"Brand: {p['name']} ({p.get('website','')}). Tagline: {p.get('tagline','')}.\n"
        f"About: {p.get('description','')}\nProducts: {', '.join(p.get('products') or [])}\n"
        f"Audience: {p.get('audience','')}\nTone: {p.get('tone','')}\n"
        f"Brand hashtags: {' '.join(p.get('hashtags') or [])}\n"
        f"Never use these words: {', '.join(p.get('banned_words') or []) or 'none'}"
    )


def clean_text(text, profile: dict) -> str:
    """Strip the brand's banned words from AI text."""
    text = str(text or "")
    for w in profile.get("banned_words") or []:
        if str(w).strip():
            text = re.sub(rf"\b{re.escape(str(w).strip())}\b", "", text, flags=re.I)
    return re.sub(r"[ \t]{2,}", " ", text).strip()
