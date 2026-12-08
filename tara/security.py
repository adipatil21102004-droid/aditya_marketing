"""Users, roles, sessions, permissions and the audit log.

Role checks happen here, in the backend. The UI hides buttons for
convenience only; every service function calls ``require()`` itself.
"""
from __future__ import annotations

import hashlib
import re
import secrets
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Any

from argon2 import PasswordHasher
from argon2.exceptions import InvalidHashError, VerificationError, VerifyMismatchError

from . import db
from .config import get_settings

ROLES = ("OWNER", "ADMIN", "MARKETING_MANAGER", "CONTENT_CREATOR", "APPROVER")

ROLE_LABELS = {
    "OWNER": "Owner",
    "ADMIN": "Admin",
    "MARKETING_MANAGER": "Marketing manager",
    "CONTENT_CREATOR": "Content creator",
    "APPROVER": "Approver",
}

# permission -> roles allowed
PERMISSIONS: dict[str, set[str]] = {
    "view": set(ROLES),
    "chat": {"OWNER", "ADMIN", "MARKETING_MANAGER", "CONTENT_CREATOR", "APPROVER"},
    "brand.edit": {"OWNER", "ADMIN", "MARKETING_MANAGER"},
    "plan.create": {"OWNER", "ADMIN", "MARKETING_MANAGER"},
    "draft.create": {"OWNER", "ADMIN", "MARKETING_MANAGER", "CONTENT_CREATOR"},
    "draft.edit": {"OWNER", "ADMIN", "MARKETING_MANAGER", "CONTENT_CREATOR", "APPROVER"},
    "review.submit": {"OWNER", "ADMIN", "MARKETING_MANAGER", "CONTENT_CREATOR"},
    "review.decide": {"OWNER", "ADMIN", "APPROVER"},
    "schedule.manage": {"OWNER", "ADMIN"},
    "publish": {"OWNER", "ADMIN"},
    "ads.draft": {"OWNER", "ADMIN", "MARKETING_MANAGER"},
    "ads.create_paused": {"OWNER", "ADMIN"},
    "ads.activate": {"OWNER"},
    "analytics.view": {"OWNER", "ADMIN", "MARKETING_MANAGER", "APPROVER"},
    "analytics.refresh": {"OWNER", "ADMIN", "MARKETING_MANAGER"},
    "leads.view": {"OWNER", "ADMIN", "MARKETING_MANAGER"},
    "users.manage": {"OWNER", "ADMIN"},
    "connections.manage": {"OWNER"},
    "audit.view": {"OWNER", "ADMIN"},
}

_hasher = PasswordHasher()
MIN_PASSWORD_LEN = 12


class PermissionDenied(Exception):
    pass


class AuthError(Exception):
    pass


@dataclass(frozen=True)
class User:
    id: int
    email: str
    name: str
    role: str

    def can(self, permission: str) -> bool:
        return self.role in PERMISSIONS.get(permission, set())


def require(actor: User | None, permission: str) -> User:
    """Raise unless the actor is an active user whose current role allows this."""
    if actor is None:
        raise PermissionDenied("Please log in.")
    with db.connect() as conn:
        row = db.one(conn, "SELECT role, is_active FROM users WHERE id = ?", (actor.id,))
    if not row or not row["is_active"]:
        raise PermissionDenied("This account is not active.")
    # Always use the role stored in the DB, not the one cached in the session.
    if row["role"] not in PERMISSIONS.get(permission, set()):
        raise PermissionDenied(
            f"Your role ({ROLE_LABELS.get(row['role'], row['role'])}) cannot do this: {permission}."
        )
    return User(actor.id, actor.email, actor.name, row["role"])


def audit(conn, user_id: int | None, action: str, entity: str | None = None,
          entity_id: int | None = None, details: dict[str, Any] | None = None) -> None:
    conn.execute(
        "INSERT INTO audit_log (ts, user_id, action, entity, entity_id, details) VALUES (?,?,?,?,?,?)",
        (db.now_iso(), user_id, action, entity, entity_id, db.dumps(details or {})),
    )


def validate_password(password: str) -> None:
    if len(password) < MIN_PASSWORD_LEN:
        raise AuthError(f"Password must be at least {MIN_PASSWORD_LEN} characters.")
    if not (re.search(r"[A-Za-z]", password) and re.search(r"\d", password)):
        raise AuthError("Password must contain letters and numbers.")


def hash_password(password: str) -> str:
    return _hasher.hash(password)


def _create_user(conn, email: str, name: str, role: str, password: str) -> int:
    if role not in ROLES:
        raise ValueError(f"Unknown role {role}")
    validate_password(password)
    email = email.strip().lower()
    if not re.fullmatch(r"[^@\s]+@[^@\s]+\.[^@\s]+", email):
        raise AuthError("Enter a valid email address.")
    if db.one(conn, "SELECT id FROM users WHERE email = ?", (email,)):
        raise AuthError("A user with this email already exists.")
    cur = conn.execute(
        "INSERT INTO users (email, name, role, password_hash, created_at) VALUES (?,?,?,?,?)",
        (email, name.strip() or email, role, hash_password(password), db.now_iso()),
    )
    return int(cur.lastrowid)


def create_owner(email: str, name: str, password: str) -> int:
    """Used by the CLI only. There is no default owner or default password."""
    with db.connect() as conn:
        if db.one(conn, "SELECT id FROM users WHERE role = 'OWNER'"):
            raise AuthError("An owner already exists.")
        uid = _create_user(conn, email, name, "OWNER", password)
        audit(conn, uid, "user.create_owner", "user", uid, {"email": email})
    return uid


def create_user(actor: User, email: str, name: str, role: str, password: str) -> int:
    actor = require(actor, "users.manage")
    if role == "OWNER":
        raise PermissionDenied("Owners can only be created from the command line.")
    if actor.role == "ADMIN" and role == "ADMIN":
        raise PermissionDenied("Only the owner can add admins.")
    with db.connect() as conn:
        uid = _create_user(conn, email, name, role, password)
        audit(conn, actor.id, "user.create", "user", uid, {"email": email, "role": role})
    return uid


def set_user_active(actor: User, user_id: int, active: bool) -> None:
    actor = require(actor, "users.manage")
    with db.connect() as conn:
        target = db.one(conn, "SELECT * FROM users WHERE id = ?", (user_id,))
        if not target:
            raise ValueError("User not found")
        if target["role"] == "OWNER":
            raise PermissionDenied("The owner account cannot be deactivated here.")
        if target["id"] == actor.id:
            raise PermissionDenied("You cannot deactivate yourself.")
        conn.execute("UPDATE users SET is_active = ? WHERE id = ?", (1 if active else 0, user_id))
        if not active:
            conn.execute("DELETE FROM sessions WHERE user_id = ?", (user_id,))
        audit(conn, actor.id, "user.activate" if active else "user.deactivate", "user", user_id)


def list_users(actor: User) -> list[dict]:
    require(actor, "users.manage")
    with db.connect() as conn:
        return db.rows(conn, "SELECT id, email, name, role, is_active, created_at FROM users ORDER BY id")


def _token_hash(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def login(email: str, password: str) -> tuple[User, str]:
    settings = get_settings()
    email = (email or "").strip().lower()
    generic = AuthError("Wrong email or password.")
    now = datetime.now(timezone.utc)
    with db.connect() as conn:
        row = db.one(conn, "SELECT * FROM users WHERE email = ?", (email,))
    if not row:
        # Spend similar time to avoid user enumeration.
        try:
            _hasher.verify(_hasher.hash("dummy-password-1"), password or "x")
        except VerificationError:
            pass
        raise generic
    if not row["is_active"]:
        raise AuthError("This account is not active.")
    if row["locked_until"] and datetime.fromisoformat(row["locked_until"]) > now:
        raise AuthError("Too many failed attempts. Try again in 15 minutes.")
    try:
        _hasher.verify(row["password_hash"], password or "")
    except (VerifyMismatchError, VerificationError, InvalidHashError):
        # Record the failure in its own committed transaction, then refuse.
        with db.connect() as conn:
            fails = conn.execute("SELECT failed_logins FROM users WHERE id = ?", (row["id"],)).fetchone()[0] + 1
            locked = None
            if fails >= settings.max_failed_logins:
                locked = (now + timedelta(minutes=15)).replace(microsecond=0).isoformat()
                fails = 0
            conn.execute("UPDATE users SET failed_logins = ?, locked_until = ? WHERE id = ?",
                         (fails, locked, row["id"]))
            audit(conn, row["id"], "auth.login_failed", "user", row["id"], {"locked": bool(locked)})
        raise generic
    token = secrets.token_urlsafe(32)
    expires = (now + timedelta(hours=settings.session_hours)).replace(microsecond=0).isoformat()
    with db.connect() as conn:
        if _hasher.check_needs_rehash(row["password_hash"]):
            conn.execute("UPDATE users SET password_hash = ? WHERE id = ?", (hash_password(password), row["id"]))
        conn.execute("UPDATE users SET failed_logins = 0, locked_until = NULL WHERE id = ?", (row["id"],))
        conn.execute("INSERT INTO sessions (token_hash, user_id, created_at, expires_at) VALUES (?,?,?,?)",
                     (_token_hash(token), row["id"], db.now_iso(), expires))
        audit(conn, row["id"], "auth.login", "user", row["id"])
    return User(row["id"], row["email"], row["name"], row["role"]), token


def user_from_session(token: str | None) -> User | None:
    if not token:
        return None
    with db.connect() as conn:
        row = db.one(
            conn,
            "SELECT u.id, u.email, u.name, u.role, u.is_active, s.expires_at FROM sessions s "
            "JOIN users u ON u.id = s.user_id WHERE s.token_hash = ?",
            (_token_hash(token),),
        )
        if not row:
            return None
        if not row["is_active"] or datetime.fromisoformat(row["expires_at"]) < datetime.now(timezone.utc):
            conn.execute("DELETE FROM sessions WHERE token_hash = ?", (_token_hash(token),))
            return None
    return User(row["id"], row["email"], row["name"], row["role"])


def logout(token: str | None) -> None:
    if not token:
        return
    with db.connect() as conn:
        row = db.one(conn, "SELECT user_id FROM sessions WHERE token_hash = ?", (_token_hash(token),))
        conn.execute("DELETE FROM sessions WHERE token_hash = ?", (_token_hash(token),))
        if row:
            audit(conn, row["user_id"], "auth.logout", "user", row["user_id"])


def audit_entries(actor: User, limit: int = 200) -> list[dict]:
    require(actor, "audit.view")
    with db.connect() as conn:
        return db.rows(
            conn,
            "SELECT a.id, a.ts, COALESCE(u.email,'system') AS user, a.action, a.entity, a.entity_id, a.details "
            "FROM audit_log a LEFT JOIN users u ON u.id = a.user_id ORDER BY a.id DESC LIMIT ?",
            (limit,),
        )
