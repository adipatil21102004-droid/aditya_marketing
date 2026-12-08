"""Creative studio (step 5): captions, hashtags, images/posters and reels.

Images: AI router (Gemini -> OpenAI -> Stability); without keys a brand-coloured
poster is drawn with Pillow. A brand bar (name + logo) is always overlaid.
Reels: LLM script -> one slide per line -> optional OpenAI TTS voiceover ->
MoviePy assembly into an MP4 (9:16).
"""
from __future__ import annotations

import json
import re
import uuid
from datetime import date
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

from .. import db
from ..ai import providers, router
from ..config import get_settings
from ..security import User, audit, require
from . import brand, learning
from .review import ReviewError, add_version

FONT_CANDIDATES_BOLD = [
    "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf", "C:/Windows/Fonts/arialbd.ttf",
    "/Library/Fonts/Arial Bold.ttf", "/System/Library/Fonts/Supplemental/Arial Bold.ttf",
]
FONT_CANDIDATES = [
    "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf", "C:/Windows/Fonts/arial.ttf",
    "/Library/Fonts/Arial.ttf", "/System/Library/Fonts/Supplemental/Arial.ttf",
]


FEST_EMOJI = {"diwali": " 🪔", "dhanteras": " 🪔", "republic": " 🇮🇳", "independence": " 🇮🇳",
              "christmas": " 🎄", "holi": " 🎨", "eid": " 🌙", "new year": " 🎆"}


def _wrap(draw, text: str, font, max_w: int) -> list[str]:
    lines, cur = [], ""
    for word in text.split():
        trial = f"{cur} {word}".strip()
        if draw.textlength(trial, font=font) <= max_w or not cur:
            cur = trial
        else:
            lines.append(cur); cur = word
    if cur:
        lines.append(cur)
    return lines


def _font(size: int, bold: bool = False):
    for path in (FONT_CANDIDATES_BOLD if bold else FONT_CANDIDATES):
        if Path(path).exists():
            return ImageFont.truetype(path, size)
    return ImageFont.load_default(size=size)


def _hex(c: str) -> tuple[int, int, int]:
    c = c.lstrip("#")
    return tuple(int(c[i:i + 2], 16) for i in (0, 2, 4))  # type: ignore[return-value]


def _media_path(ext: str) -> Path:
    d = get_settings().media_dir
    d.mkdir(parents=True, exist_ok=True)
    return d / f"{date.today():%Y%m%d}_{uuid.uuid4().hex[:10]}.{ext}"


def clean_banned(text: str, banned: list[str]) -> str:
    for w in banned:
        if w.strip():
            text = re.sub(rf"\b{re.escape(w.strip())}\b", "", text, flags=re.I)
    return re.sub(r"[ \t]{2,}", " ", text).replace(" ,", ",").replace(" .", ".").strip()


# ---------------------------------------------------------------- captions
def _offline_caption(item: dict, profile: dict, style: dict) -> dict:
    full = profile.get("products") or [profile["name"]]
    products = [x.split("(")[0].split(":")[0].strip() for x in full]
    idea_l = (item.get("idea") or "").lower()
    idx = next((i for i, x in enumerate(products) if x and x.lower() in idea_l), sum(map(ord, idea_l)) % len(products))
    product = products[idx]
    about = full[idx].split(":", 1)[1].strip() if ":" in full[idx] else ""
    fest = item.get("festival")
    hook = {
        "Festival greeting": f"Happy {fest}!" if fest else "Warm wishes from all of us!",
        "Festival teaser": f"{fest} is almost here." if fest else "Something special is coming.",
        "How-to tip": "One small tip that saves you time today.",
        "Myth vs fact": "Myth or fact? Let's clear it up.",
        "Quick checklist": "Save this checklist for later.",
        "Behind the scenes": "A quick look at how we build.",
        "Founder note": "A short note from our founder.",
    }.get(item.get("theme") or "", f"Meet {product}." if (item.get("theme") or "").startswith("Ad-hoc")
          else f"{item.get('theme') or 'Today'}: {product}.")
    body = f"{product}: {about}." if about else (item.get("idea") or f"Here's how {product} helps.")
    if fest and "Festival" in (item.get("theme") or ""):
        body = f"As we celebrate {fest}, here's to new beginnings. {product} is here to help you take the next step."
    cta = "Try it free: link in bio." if item["platform"] == "instagram" else f"Learn more at {profile.get('website') or 'our website'}."
    fest_emoji = next((e for k, e in FEST_EMOJI.items() if fest and k in fest.lower()), " 🎉")
    emoji = "" if style.get("few_emoji") else (" ✨" if not fest else fest_emoji)
    caption = f"{hook}{emoji}\n\n{body}\n\n{cta}" if not style.get("short") else f"{hook}{emoji} {body} {cta}"
    fest_tag = ["#" + re.sub(r"\W", "", fest)] if fest else []
    product_tag = "#" + re.sub(r"\W", "", product)
    tags = list(dict.fromkeys((profile.get("hashtags") or [])[:3] + fest_tag + [product_tag, "#MadeInIndia"]))
    tags = [t for t in tags if t.lower() not in {a.lower() for a in style.get("avoid", set())} and len(t) > 1]
    if style.get("few_hashtags"):
        tags = tags[:3]
    headline = (f"Happy {fest}" if fest and "greeting" in (item.get("theme") or "").lower() else
                (item.get("idea") or product))[:70]
    return {"caption": caption, "hashtags": tags[:8], "headline": headline,
            "script": [hook, f"{product}: {body[:90]}", "Made for people, built with AI.", cta]}


def generate_copy(item: dict, profile: dict) -> tuple[dict, str]:
    style = learning.caption_style()
    prompt = (
        f"Write a {item['platform']} {item['format']} post.\n{brand.brand_brief(profile)}\n"
        f"Date: {item['date']}. Theme: {item.get('theme')}. Festival: {item.get('festival') or 'none'}.\n"
        f"Idea: {item.get('idea')}\nOWNER PREFERENCES:\n{learning.preferences_text()}\n\n"
        "Do not invent statistics, testimonials, prices or discounts. "
        'Return JSON {"caption": "...", "hashtags": ["#..."], "headline": "max 8 words for the image", '
        '"script": ["4 short lines for a reel: hook, point, point, call to action"]}'
    )

    def validate(t: str):
        d = router.parse_json(t)
        if not (isinstance(d.get("caption"), str) and d["caption"].strip()):
            raise ValueError("no caption")
        return d

    res = router.text("creative.copy", prompt, want_json=True, validate=validate,
                      offline=lambda: json.dumps(_offline_caption(item, profile, style)))
    data = res.json()
    banned = profile.get("banned_words") or []
    data["caption"] = clean_banned(data["caption"], banned)
    tags = data.get("hashtags") or []
    data["hashtags"] = [t if t.startswith("#") else f"#{t}" for t in (str(x).strip() for x in tags) if t][:12]
    data["headline"] = clean_banned(str(data.get("headline") or item.get("idea") or "")[:80], banned)
    script = data.get("script") or []
    data["script"] = [clean_banned(str(s), banned) for s in script][:6] or [data["headline"]]
    return data, res.provider


# ---------------------------------------------------------------- images
def draw_poster(profile: dict, headline: str, subline: str, size: tuple[int, int], tag: str = "") -> Image.Image:
    colors = profile.get("colors") or brand.DEFAULT_COLORS
    c1, c2 = _hex(colors[0]), _hex(colors[1] if len(colors) > 1 else colors[0])
    w, h = size
    img = Image.new("RGB", size, c1)
    px = ImageDraw.Draw(img)
    for y in range(h):  # vertical gradient
        t = y / h
        px.line([(0, y), (w, y)], fill=tuple(int(c1[i] * (1 - t * 0.55) + c2[i] * t * 0.55) for i in range(3)))
    px.ellipse([w * 0.55, -h * 0.15, w * 1.25, h * 0.45], fill=tuple(min(255, v + 25) for v in c1))
    px.rectangle([0, 0, w, 12], fill=c2)
    headline = re.sub(r"https?://(www\.)?", "", headline).rstrip("/.")
    margin = int(w * 0.08)
    f_head = _font(int(w * 0.08), True)
    f_sub = _font(int(w * 0.04))
    head_lines = _wrap(px, headline, f_head, w - 2 * margin)[:4]
    sub_lines = _wrap(px, subline, f_sub, w - 2 * margin)[:4]
    block = (int(w * 0.11) if tag else 0) + len(head_lines) * int(w * 0.105) + len(sub_lines) * int(w * 0.055)
    y = max(int(h * 0.12), int((h * 0.9 - block) / 2))
    if tag:
        f = _font(int(w * 0.035), True)
        tw = px.textlength(tag.upper(), font=f)
        px.rounded_rectangle([margin, y, margin + tw + 40, y + int(w * 0.06)], radius=24, fill=c2)
        px.text((margin + 20, y + int(w * 0.012)), tag.upper(), font=f, fill=c1)
        y += int(w * 0.11)
    for line in head_lines:
        px.text((margin, y), line, font=f_head, fill="white")
        y += int(w * 0.105)
    y += int(w * 0.03)
    for line in sub_lines:
        px.text((margin, y), line, font=f_sub, fill=(235, 235, 245))
        y += int(w * 0.055)
    return img


def brand_overlay(img: Image.Image, profile: dict) -> Image.Image:
    img = img.convert("RGB")
    w, h = img.size
    colors = profile.get("colors") or brand.DEFAULT_COLORS
    bar_h = int(h * 0.09)
    draw = ImageDraw.Draw(img, "RGBA")
    draw.rectangle([0, h - bar_h, w, h], fill=(*_hex(colors[0]), 235))
    x = int(w * 0.05)
    logo = profile.get("logo_path")
    if logo and Path(logo).exists():
        try:
            lg = Image.open(logo).convert("RGBA")
            lg.thumbnail((bar_h - 16, bar_h - 16))
            img.paste(lg, (x, h - bar_h + 8), lg)
            x += lg.size[0] + 16
        except OSError:
            pass
    f = _font(int(bar_h * 0.38), True)
    draw.text((x, h - bar_h + bar_h * 0.28), profile["name"], font=f, fill="white")
    site = (profile.get("website") or "").replace("https://", "").replace("http://", "").rstrip("/")
    if site:
        fs = _font(int(bar_h * 0.28))
        draw.text((w - int(w * 0.05) - draw.textlength(site, font=fs), h - bar_h + bar_h * 0.34), site,
                  font=fs, fill=_hex(colors[1] if len(colors) > 1 else "#FFFFFF"))
    return img


def make_image(item: dict, profile: dict, copy: dict, size=(1080, 1080), aspect="1:1") -> tuple[str, str]:
    prompt = (f"Social media poster for {profile['name']}: {copy['headline']}. Theme {item.get('theme')}. "
              f"{'Festival: ' + item['festival'] + '. ' if item.get('festival') else ''}"
              f"Brand colours {', '.join(profile.get('colors') or [])}. Clean, modern, no text, no logos.")
    res = router.image("creative.image", prompt, aspect)
    if res.data:
        import io
        img = Image.open(io.BytesIO(res.data)).convert("RGB")
        img = img.resize(size) if img.size != size else img
    else:
        img = draw_poster(profile, copy["headline"], (profile.get("tagline") or "")[:90], size,
                          tag=item.get("festival") or item.get("theme") or "")
    img = brand_overlay(img, profile)
    path = _media_path("png")
    img.save(path, "PNG")
    return str(path), res.provider


def make_reel(item: dict, profile: dict, copy: dict) -> tuple[str | None, str, list[str]]:
    """Return (mp4 path or None, provider note, slide image paths)."""
    slides = []
    lines = copy["script"][:5]
    for i, line in enumerate(lines):
        sub = profile["name"] if i == len(lines) - 1 else (item.get("festival") or item.get("theme") or "")
        img = draw_poster(profile, line, "", (720, 1280), tag=sub if i == 0 else "")
        img = brand_overlay(img, profile)
        p = _media_path("png")
        img.save(p, "PNG")
        slides.append(str(p))
    note = "slideshow"
    audio_path = None
    s = get_settings()
    if s.key_for("openai"):
        try:
            audio = providers.tts_openai(s, " ".join(lines))
            audio_path = _media_path("mp3")
            audio_path.write_bytes(audio)
            note = "slideshow + openai voiceover"
        except providers.ProviderError:
            audio_path = None
    try:
        from moviepy import AudioFileClip, ImageClip, concatenate_videoclips

        per = 2.5
        if audio_path:
            narration = AudioFileClip(str(audio_path))
            per = max(2.0, narration.duration / len(slides))
        clips = [ImageClip(p).with_duration(per) for p in slides]
        video = concatenate_videoclips(clips, method="compose")
        if audio_path:
            video = video.with_audio(narration.with_duration(min(narration.duration, video.duration)))
        out = _media_path("mp4")
        video.write_videofile(str(out), fps=24, codec="libx264", audio=bool(audio_path),
                              audio_codec="aac", logger=None, preset="ultrafast")
        video.close()
        return str(out), note, slides
    except Exception as exc:  # moviepy/ffmpeg missing: keep slides, explain
        return None, f"slides only (video assembly unavailable: {exc.__class__.__name__})", slides


# ---------------------------------------------------------------- drafts
def create_draft(actor: User, item_id: int) -> int:
    """Generate copy + media for a planned item. Returns the new version id."""
    actor = require(actor, "draft.create")
    profile = brand.require_reviewed_profile()
    with db.connect() as conn:
        item = db.one(conn, "SELECT * FROM content_items WHERE id = ?", (item_id,))
    if not item:
        raise ReviewError("Item not found.")
    if item["status"] not in {"planned", "draft", "skipped"}:
        raise ReviewError(f"Item is {item['status']}; drafts can only be regenerated before review.")
    copy, text_provider = generate_copy(item, profile)
    image_path = video_path = None
    script = None
    media_note = ""
    if item["format"] == "image":
        image_path, media_note = make_image(item, profile, copy)
    elif item["format"] == "reel":
        video_path, media_note, slides = make_reel(item, profile, copy)
        image_path = slides[0]  # cover
        script = "\n".join(copy["script"])
    with db.connect() as conn:
        vid = add_version(conn, item_id, actor.id, copy["caption"], copy["hashtags"], image_path, video_path,
                          script, f"text:{text_provider}; media:{media_note or 'none'}",
                          "AI draft")
        conn.execute("UPDATE content_items SET status = 'draft' WHERE id = ?", (item_id,))
        audit(conn, actor.id, "draft.created", "content_item", item_id,
              {"version_id": vid, "text_provider": text_provider, "media": media_note})
    return vid


def create_item(actor: User, platform: str, fmt: str, idea: str, on: str | None = None,
                theme: str = "Ad-hoc post", festival: str | None = None) -> int:
    actor = require(actor, "draft.create")
    with db.connect() as conn:
        cur = conn.execute(
            "INSERT INTO content_items (plan_id, date, platform, format, theme, festival, idea, status, created_by, "
            "created_at) VALUES (NULL,?,?,?,?,?,?, 'planned', ?, ?)",
            (on or date.today().isoformat(), platform, fmt, theme, festival, idea, actor.id, db.now_iso()),
        )
        iid = int(cur.lastrowid)
        audit(conn, actor.id, "item.created", "content_item", iid, {"idea": idea, "format": fmt})
    return iid
