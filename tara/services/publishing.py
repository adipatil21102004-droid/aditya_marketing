"""Scheduling and publishing (steps 8a and 9).

* Only OWNER/ADMIN can schedule or publish, and only the exact approved version.
* Auto-publish is OFF by default: when a scheduled time arrives the post is
  marked "ready" and an Owner/Admin presses "Publish now". With
  TARA_AUTO_PUBLISH=true the scheduler worker publishes it at the set time.
* Publish mode is dry_run by default (simulated, nothing leaves the app).
  TARA_PUBLISH_MODE=live uses the official Meta Graph and LinkedIn APIs.
"""
from __future__ import annotations

import uuid
from datetime import datetime, timezone

from .. import db
from ..config import get_settings
from ..integrations import linkedin, meta
from ..security import User, audit, require
from .review import ReviewError, assert_publishable

PLATFORMS = ("instagram", "facebook", "linkedin")


class PublishError(Exception):
    pass


def _utc(dt: datetime) -> str:
    if dt.tzinfo is None:
        dt = dt.astimezone()  # treat naive as local time
    return dt.astimezone(timezone.utc).replace(microsecond=0).isoformat()


def schedule(actor: User, item_id: int, platforms: list[str], run_at: datetime) -> list[int]:
    actor = require(actor, "schedule.manage")
    platforms = [p for p in platforms if p in PLATFORMS]
    if not platforms:
        raise PublishError("Pick at least one platform.")
    ids = []
    with db.connect() as conn:
        item = db.one(conn, "SELECT * FROM content_items WHERE id = ?", (item_id,))
        if not item or item["status"] not in {"approved", "scheduled"}:
            raise ReviewError("Only approved items can be scheduled.")
        v = assert_publishable(conn, item_id, item["approved_version_id"])
        if any(p == "instagram" for p in platforms) and not (v["image_path"] or v["video_path"]):
            raise PublishError("Instagram needs an image or video.")
        for p in platforms:
            cur = conn.execute("INSERT INTO schedules (item_id, version_id, platform, run_at, status, created_by, "
                               "created_at) VALUES (?,?,?,?, 'pending', ?, ?)",
                               (item_id, v["id"], p, _utc(run_at), actor.id, db.now_iso()))
            ids.append(int(cur.lastrowid))
        conn.execute("UPDATE content_items SET status = 'scheduled' WHERE id = ?", (item_id,))
        audit(conn, actor.id, "schedule.created", "content_item", item_id,
              {"version_id": v["id"], "platforms": platforms, "run_at": _utc(run_at)})
    return ids


def cancel(actor: User, schedule_id: int) -> None:
    actor = require(actor, "schedule.manage")
    with db.connect() as conn:
        s = db.one(conn, "SELECT * FROM schedules WHERE id = ?", (schedule_id,))
        if not s or s["status"] not in {"pending", "ready"}:
            raise PublishError("Only pending or ready schedules can be cancelled.")
        conn.execute("UPDATE schedules SET status = 'cancelled' WHERE id = ?", (schedule_id,))
        left = conn.execute("SELECT COUNT(*) FROM schedules WHERE item_id = ? AND status IN ('pending','ready')",
                            (s["item_id"],)).fetchone()[0]
        done = conn.execute("SELECT COUNT(*) FROM schedules WHERE item_id = ? AND status = 'published'",
                            (s["item_id"],)).fetchone()[0]
        if not left:
            conn.execute("UPDATE content_items SET status = ? WHERE id = ?",
                         ("published" if done else "approved", s["item_id"]))
        audit(conn, actor.id, "schedule.cancelled", "schedule", schedule_id)


def list_schedules(statuses: tuple[str, ...] = ("pending", "ready", "published", "failed")) -> list[dict]:
    with db.connect() as conn:
        return db.rows(
            conn,
            f"SELECT s.*, i.theme, i.format, i.date, v.caption, v.version_no, v.image_path FROM schedules s "
            f"JOIN content_items i ON i.id = s.item_id JOIN content_versions v ON v.id = s.version_id "
            f"WHERE s.status IN ({','.join('?' * len(statuses))}) ORDER BY s.run_at",
            statuses,
        )


def _send(platform: str, version: dict) -> tuple[str, str, str]:
    """Return (mode, external_id, response note). Raises on failure in live mode."""
    tags = " ".join(db.loads(version["hashtags"], []))
    text = f"{version['caption']}\n\n{tags}".strip()
    if not get_settings().live_publishing:
        return "dry_run", f"dryrun-{platform}-{uuid.uuid4().hex[:8]}", "Simulated publish (dry-run mode)."
    if platform == "instagram":
        return "live", meta.publish_instagram(version, text), "Published via Instagram Graph API."
    if platform == "facebook":
        return "live", meta.publish_facebook(version, text), "Published via Facebook Pages API."
    if platform == "linkedin":
        return "live", linkedin.publish(version, text), "Published via LinkedIn Posts API."
    raise PublishError(f"Unknown platform {platform}")


def _publish(schedule_id: int, actor_id: int | None) -> dict:
    # 1) check in a short transaction
    with db.connect() as conn:
        s = db.one(conn, "SELECT * FROM schedules WHERE id = ?", (schedule_id,))
        if not s or s["status"] not in {"pending", "ready"}:
            raise PublishError("This schedule is not waiting to publish.")
        version = assert_publishable(conn, s["item_id"], s["version_id"])
    # 2) call the platform outside any DB lock
    try:
        mode, ext_id, note = _send(s["platform"], version)
        status = "published"
    except Exception as exc:  # noqa: BLE001 - record any platform error
        mode, ext_id, note, status = "live", None, str(exc)[:500], "failed"
    # 3) record
    with db.connect() as conn:
        conn.execute("UPDATE schedules SET status = ? WHERE id = ?", (status, schedule_id))
        conn.execute("INSERT INTO publish_log (schedule_id, item_id, version_id, platform, mode, status, external_id, "
                     "response, published_by, ts) VALUES (?,?,?,?,?,?,?,?,?,?)",
                     (schedule_id, s["item_id"], s["version_id"], s["platform"], mode, status, ext_id, note,
                      actor_id, db.now_iso()))
        left = conn.execute("SELECT COUNT(*) FROM schedules WHERE item_id = ? AND status IN ('pending','ready')",
                            (s["item_id"],)).fetchone()[0]
        any_ok = conn.execute("SELECT COUNT(*) FROM schedules WHERE item_id = ? AND status = 'published'",
                              (s["item_id"],)).fetchone()[0]
        if not left:
            conn.execute("UPDATE content_items SET status = ? WHERE id = ?",
                         ("published" if any_ok else "failed", s["item_id"]))
        audit(conn, actor_id, f"publish.{status}", "schedule", schedule_id,
              {"platform": s["platform"], "mode": mode, "external_id": ext_id, "version_id": s["version_id"]})
    return {"status": status, "mode": mode, "external_id": ext_id, "note": note}


def publish_now(actor: User, schedule_id: int) -> dict:
    actor = require(actor, "publish")
    return _publish(schedule_id, actor.id)


def run_due(now: datetime | None = None) -> dict:
    """Scheduler tick (run by `python cli.py scheduler`). Never publishes unapproved content."""
    now_s = _utc(now or datetime.now(timezone.utc))
    result = {"ready": 0, "published": 0, "failed": 0}
    with db.connect() as conn:
        due = db.rows(conn, "SELECT * FROM schedules WHERE status = 'pending' AND run_at <= ?", (now_s,))
    for s in due:
        if get_settings().auto_publish:
            out = _publish(s["id"], s["created_by"])
            result[out["status"]] += 1
        else:
            with db.connect() as conn:
                conn.execute("UPDATE schedules SET status = 'ready' WHERE id = ? AND status = 'pending'", (s["id"],))
                audit(conn, None, "schedule.ready", "schedule", s["id"],
                      {"note": "auto-publish is off; waiting for Owner/Admin to publish"})
            result["ready"] += 1
    return result


def publish_log(limit: int = 100) -> list[dict]:
    with db.connect() as conn:
        return db.rows(conn, "SELECT p.*, u.email AS by_user FROM publish_log p LEFT JOIN users u "
                             "ON u.id = p.published_by ORDER BY p.id DESC LIMIT ?", (limit,))
