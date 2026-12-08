"""Versions and owner review (steps 5-7).

* Every change creates a new immutable ``content_versions`` row.
* Approve: locks that exact version (id + content hash) and writes the audit log.
  Approvers cannot approve a version they created (no self-approval).
* Edit: creates a new version, clears any approval, sends it back to review,
  and feeds the learning loop.
* Skip: archives the item and feeds the learning loop.
"""
from __future__ import annotations

import hashlib
import json
from pathlib import Path

from .. import db
from ..security import PermissionDenied, User, audit, require
from . import learning


class ReviewError(Exception):
    pass


def _file_sha(path: str | None) -> str:
    if not path or not Path(path).exists():
        return ""
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def content_hash(caption: str, hashtags: list[str], image_path: str | None, video_path: str | None,
                 script: str | None) -> str:
    payload = json.dumps({"caption": caption, "hashtags": hashtags, "image": _file_sha(image_path),
                          "video": _file_sha(video_path), "script": script or ""}, sort_keys=True)
    return hashlib.sha256(payload.encode()).hexdigest()


def add_version(conn, item_id: int, actor_id: int, caption: str, hashtags: list[str],
                image_path: str | None, video_path: str | None, script: str | None,
                provider: str | None, note: str | None) -> int:
    n = conn.execute("SELECT COALESCE(MAX(version_no), 0) + 1 FROM content_versions WHERE item_id = ?",
                     (item_id,)).fetchone()[0]
    h = content_hash(caption, hashtags, image_path, video_path, script)
    cur = conn.execute(
        "INSERT INTO content_versions (item_id, version_no, caption, hashtags, image_path, video_path, script, "
        "content_hash, provider, note, created_by, created_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
        (item_id, n, caption, db.dumps(hashtags), image_path, video_path, script, h, provider, note,
         actor_id, db.now_iso()),
    )
    vid = int(cur.lastrowid)
    conn.execute("UPDATE content_items SET current_version_id = ?, approved_version_id = NULL WHERE id = ?",
                 (vid, item_id))
    return vid


def get_item(item_id: int) -> dict:
    with db.connect() as conn:
        item = db.one(conn, "SELECT * FROM content_items WHERE id = ?", (item_id,))
        if not item:
            raise ReviewError("Content item not found.")
        item["versions"] = db.rows(conn, "SELECT v.*, u.name AS author FROM content_versions v "
                                         "JOIN users u ON u.id = v.created_by WHERE item_id = ? ORDER BY version_no",
                                   (item_id,))
        item["approvals"] = db.rows(conn, "SELECT a.*, u.name AS reviewer FROM approvals a JOIN users u "
                                          "ON u.id = a.reviewer_id WHERE item_id = ? ORDER BY a.id", (item_id,))
    for v in item["versions"]:
        v["hashtags"] = db.loads(v["hashtags"], [])
    item["current"] = next((v for v in item["versions"] if v["id"] == item["current_version_id"]), None)
    return item


def list_items(status: str | None = None, statuses: tuple[str, ...] | None = None) -> list[dict]:
    sql = ("SELECT i.*, v.caption, v.image_path, v.video_path, v.version_no FROM content_items i "
           "LEFT JOIN content_versions v ON v.id = i.current_version_id")
    params: tuple = ()
    if status:
        sql += " WHERE i.status = ?"; params = (status,)
    elif statuses:
        sql += f" WHERE i.status IN ({','.join('?' * len(statuses))})"; params = statuses
    sql += " ORDER BY i.date, i.id"
    with db.connect() as conn:
        return db.rows(conn, sql, params)


def submit_for_review(actor: User, item_id: int) -> None:
    actor = require(actor, "review.submit")
    with db.connect() as conn:
        item = db.one(conn, "SELECT * FROM content_items WHERE id = ?", (item_id,))
        if not item or not item["current_version_id"]:
            raise ReviewError("Create a draft first.")
        if item["status"] not in {"draft"}:
            raise ReviewError(f"Item is {item['status']}, not a draft.")
        conn.execute("UPDATE content_items SET status = 'in_review' WHERE id = ?", (item_id,))
        audit(conn, actor.id, "review.submitted", "content_item", item_id,
              {"version_id": item["current_version_id"]})


def approve(actor: User, item_id: int, version_id: int, comment: str = "") -> None:
    """Approve exactly ``version_id``. Fails if the item changed since the reviewer looked at it."""
    actor = require(actor, "review.decide")
    with db.connect() as conn:
        item = db.one(conn, "SELECT * FROM content_items WHERE id = ?", (item_id,))
        if not item:
            raise ReviewError("Item not found.")
        if item["status"] != "in_review":
            raise ReviewError(f"Only items in review can be approved (this one is {item['status']}).")
        if item["current_version_id"] != version_id:
            raise ReviewError("This item changed while you were reviewing. Reload and review the latest version.")
        v = db.one(conn, "SELECT * FROM content_versions WHERE id = ?", (version_id,))
        if v["created_by"] == actor.id:
            raise PermissionDenied("You cannot approve a version you created. Ask another approver.")
        h = content_hash(v["caption"], db.loads(v["hashtags"], []), v["image_path"], v["video_path"], v["script"])
        if h != v["content_hash"]:
            raise ReviewError("Media files changed on disk after this version was saved. Create a new version.")
        conn.execute("UPDATE content_items SET status = 'approved', approved_version_id = ? WHERE id = ?",
                     (version_id, item_id))
        conn.execute("INSERT INTO approvals (item_id, version_id, content_hash, decision, reviewer_id, comment, ts) "
                     "VALUES (?,?,?,'approved',?,?,?)", (item_id, version_id, h, actor.id, comment, db.now_iso()))
        audit(conn, actor.id, "review.approved", "content_item", item_id,
              {"version_id": version_id, "version_no": v["version_no"], "content_hash": h})


def edit(actor: User, item_id: int, caption: str, hashtags: list[str], note: str = "") -> int:
    """Create a new version with edited text. Media is carried over. Returns the new version id."""
    actor = require(actor, "draft.edit")
    caption = caption.strip()
    if not caption:
        raise ReviewError("Caption cannot be empty.")
    with db.connect() as conn:
        item = db.one(conn, "SELECT * FROM content_items WHERE id = ?", (item_id,))
        if not item or not item["current_version_id"]:
            raise ReviewError("Item has no draft yet.")
        if item["status"] in {"published", "scheduled"}:
            raise ReviewError("Cancel the schedule before editing.")
        if actor.role == "APPROVER" and item["status"] != "in_review":
            raise PermissionDenied("Approvers can only edit items that are in review.")
        old = db.one(conn, "SELECT * FROM content_versions WHERE id = ?", (item["current_version_id"],))
        tags = [t if t.startswith("#") else f"#{t}" for t in (h.strip() for h in hashtags) if t]
        vid = add_version(conn, item_id, actor.id, caption, tags, old["image_path"], old["video_path"],
                          old["script"], "human-edit", note or "edited")
        new = db.one(conn, "SELECT * FROM content_versions WHERE id = ?", (vid,))
        learned = learning.record_edit(conn, item_id, old, new)
        was_review = item["status"] in {"in_review", "approved"}
        conn.execute("UPDATE content_items SET status = ? WHERE id = ?",
                     ("in_review" if was_review else "draft", item_id))
        if was_review:
            conn.execute("INSERT INTO approvals (item_id, version_id, content_hash, decision, reviewer_id, comment, "
                         "ts) VALUES (?,?,?,'edited',?,?,?)",
                         (item_id, old["id"], old["content_hash"], actor.id, note, db.now_iso()))
        audit(conn, actor.id, "review.edited", "content_item", item_id,
              {"from_version": old["version_no"], "new_version_id": vid, "learned": learned})
    return vid


def skip(actor: User, item_id: int, reason: str = "") -> None:
    actor = require(actor, "review.decide")
    with db.connect() as conn:
        item = db.one(conn, "SELECT * FROM content_items WHERE id = ?", (item_id,))
        if not item:
            raise ReviewError("Item not found.")
        if item["status"] in {"published", "scheduled"}:
            raise ReviewError("Cancel the schedule first.")
        if item["current_version_id"]:
            v = db.one(conn, "SELECT content_hash FROM content_versions WHERE id = ?", (item["current_version_id"],))
            conn.execute("INSERT INTO approvals (item_id, version_id, content_hash, decision, reviewer_id, comment, "
                         "ts) VALUES (?,?,?,'skipped',?,?,?)",
                         (item_id, item["current_version_id"], v["content_hash"], actor.id, reason, db.now_iso()))
        conn.execute("UPDATE content_items SET status = 'skipped', approved_version_id = NULL WHERE id = ?",
                     (item_id,))
        learning.record_skip(conn, item_id, item["format"], item["theme"], reason)
        audit(conn, actor.id, "review.skipped", "content_item", item_id, {"reason": reason})


def assert_publishable(conn, item_id: int, version_id: int) -> dict:
    """Guard used by the scheduler, publisher and ads: only the exact approved version may go out."""
    item = db.one(conn, "SELECT * FROM content_items WHERE id = ?", (item_id,))
    if not item or item["approved_version_id"] is None:
        raise ReviewError("This item is not approved.")
    if item["approved_version_id"] != version_id or item["current_version_id"] != version_id:
        raise ReviewError("Only the exact approved version can be used.")
    v = db.one(conn, "SELECT * FROM content_versions WHERE id = ?", (version_id,))
    ok = db.one(conn, "SELECT id FROM approvals WHERE item_id = ? AND version_id = ? AND decision = 'approved' "
                      "AND content_hash = ?", (item_id, version_id, v["content_hash"]))
    if not ok:
        raise ReviewError("No approval record matches this version's content.")
    h = content_hash(v["caption"], db.loads(v["hashtags"], []), v["image_path"], v["video_path"], v["script"])
    if h != v["content_hash"]:
        raise ReviewError("Approved media changed on disk. Re-approve a new version.")
    return v
