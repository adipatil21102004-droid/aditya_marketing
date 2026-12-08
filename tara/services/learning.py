"""Learning loop (step 11): learn from owner edits, skips and post results.

Signals are stored in ``owner_preferences`` and turned into
(a) a short "owner preferences" text that goes into every planning and
caption prompt, and (b) format/theme weights used by the planner.
"""
from __future__ import annotations

import re
from collections import Counter, defaultdict

from .. import db

EMOJI_RE = re.compile("[\U0001F300-\U0001FAFF☀-➿]")
WORD_RE = re.compile(r"[A-Za-z][A-Za-z'-]{3,}")


def _add(conn, kind: str, key: str, value: str, weight: float = 1.0, item_id: int | None = None) -> None:
    conn.execute(
        "INSERT INTO owner_preferences (kind, key, value, weight, source_item, created_at) VALUES (?,?,?,?,?,?)",
        (kind, key, value, weight, item_id, db.now_iso()),
    )


def record_edit(conn, item_id: int, old: dict, new: dict) -> list[str]:
    """Compare two versions and store what the editor changed."""
    learned = []
    o, n = old["caption"], new["caption"]
    if len(n) < len(o) * 0.8:
        _add(conn, "edit", "length", "shorter", item_id=item_id); learned.append("prefers shorter captions")
    elif len(n) > len(o) * 1.25:
        _add(conn, "edit", "length", "longer", item_id=item_id); learned.append("prefers longer captions")
    oe, ne = len(EMOJI_RE.findall(o)), len(EMOJI_RE.findall(n))
    if oe and ne < oe:
        _add(conn, "edit", "emoji", "fewer", item_id=item_id); learned.append("prefers fewer emojis")
    elif ne > oe:
        _add(conn, "edit", "emoji", "more", item_id=item_id); learned.append("likes emojis")
    oh, nh = db.loads(old.get("hashtags"), []), db.loads(new.get("hashtags"), [])
    if isinstance(oh, list) and isinstance(nh, list):
        if len(nh) < len(oh):
            _add(conn, "edit", "hashtags", "fewer", item_id=item_id); learned.append("prefers fewer hashtags")
        for tag in set(oh) - set(nh):
            _add(conn, "edit", "avoid_hashtag", tag, item_id=item_id)
    removed = {w.lower() for w in WORD_RE.findall(o)} - {w.lower() for w in WORD_RE.findall(n)}
    for w in sorted(removed)[:5]:
        _add(conn, "edit", "removed_word", w, weight=0.5, item_id=item_id)
    return learned


def record_skip(conn, item_id: int, fmt: str, theme: str | None, reason: str | None) -> None:
    _add(conn, "skip", "format", fmt, item_id=item_id)
    if theme:
        _add(conn, "skip", "theme", theme, item_id=item_id)
    if reason:
        _add(conn, "skip", "reason", reason[:200], item_id=item_id)


def refresh_performance(conn) -> None:
    """Recompute performance signals from metrics (engagement rate per format/theme/platform)."""
    conn.execute("DELETE FROM owner_preferences WHERE kind = 'performance'")
    for dim in ("format", "theme", "platform"):
        rows = db.rows(
            conn,
            f"SELECT {dim} AS k, SUM(reach) AS reach, SUM(likes+comments+shares+saves) AS eng "
            f"FROM metrics WHERE entity_type='post' AND {dim} IS NOT NULL GROUP BY {dim}",
        )
        for r in rows:
            if r["reach"]:
                _add(conn, "performance", dim, r["k"], weight=round(r["eng"] / r["reach"], 4))


def summary() -> dict:
    with db.connect() as conn:
        prefs = db.rows(conn, "SELECT kind, key, value, weight FROM owner_preferences")
    counts: Counter = Counter()
    perf: dict[str, dict[str, float]] = defaultdict(dict)
    avoid_words: Counter = Counter()
    skipped_formats: Counter = Counter()
    reasons = []
    for p in prefs:
        if p["kind"] == "edit" and p["key"] in {"length", "emoji", "hashtags"}:
            counts[(p["key"], p["value"])] += 1
        elif p["kind"] == "edit" and p["key"] in {"removed_word", "avoid_hashtag"}:
            avoid_words[p["value"]] += 1
        elif p["kind"] == "skip" and p["key"] == "format":
            skipped_formats[p["value"]] += 1
        elif p["kind"] == "skip" and p["key"] == "reason":
            reasons.append(p["value"])
        elif p["kind"] == "performance":
            perf[p["key"]][p["value"]] = p["weight"]
    return {"edit_counts": counts, "performance": perf, "avoid": avoid_words,
            "skipped_formats": skipped_formats, "skip_reasons": reasons[-5:]}


def preferences_text() -> str:
    s = summary()
    lines = []
    for (key, value), n in s["edit_counts"].most_common():
        label = {"length": f"{value} captions", "emoji": f"{value} emojis", "hashtags": f"{value} hashtags"}[key]
        lines.append(f"- Owner prefers {label} (seen in {n} edit{'s' if n > 1 else ''}).")
    repeated = [w for w, n in s["avoid"].items() if n >= 2]
    if repeated:
        lines.append(f"- Owner keeps removing: {', '.join(sorted(repeated)[:10])}. Avoid them.")
    for fmt, n in s["skipped_formats"].most_common(2):
        lines.append(f"- {n} {fmt} draft(s) were skipped; use this format less.")
    for r in s["skip_reasons"]:
        lines.append(f"- Skip reason given: \"{r}\".")
    for dim, vals in s["performance"].items():
        if len(vals) > 1:
            best = max(vals, key=vals.get)
            lines.append(f"- Best {dim} by engagement rate: {best} ({vals[best]:.1%}).")
    return "\n".join(lines) if lines else "- No owner preferences learned yet."


def format_weights() -> dict[str, float]:
    s = summary()
    weights = {"image": 1.0, "reel": 1.0, "text": 0.4}
    perf = s["performance"].get("format", {})
    if perf:
        top = max(perf.values()) or 1
        for fmt, rate in perf.items():
            if fmt in weights:
                weights[fmt] *= 0.6 + 0.8 * (rate / top)
    for fmt, n in s["skipped_formats"].items():
        if fmt in weights:
            weights[fmt] *= max(0.3, 1 - 0.15 * n)
    return weights


def caption_style() -> dict:
    s = summary()
    c = s["edit_counts"]
    return {
        "short": c[("length", "shorter")] > c[("length", "longer")],
        "few_emoji": c[("emoji", "fewer")] > c[("emoji", "more")],
        "few_hashtags": c[("hashtags", "fewer")] > 0,
        "avoid": {w for w, n in s["avoid"].items() if n >= 2},
    }
