"""Platform access tokens, encrypted at rest with Fernet (TOKEN_ENCRYPTION_KEY in .env).

Lookup order: encrypted token saved by the owner in Settings -> value in .env.
"""
from __future__ import annotations

from cryptography.fernet import Fernet, InvalidToken

from .. import db
from ..config import get_settings
from ..security import User, audit, require

ENV_FALLBACK = {
    "meta": "meta_access_token",
    "meta_page": "meta_page_access_token",
    "linkedin": "linkedin_access_token",
}


class TokenError(Exception):
    pass


def _fernet() -> Fernet:
    key = get_settings().token_encryption_key
    if not key:
        raise TokenError("Set TOKEN_ENCRYPTION_KEY in .env (python cli.py gen-key) to store tokens in the app.")
    return Fernet(key.encode())


def save_token(actor: User, platform: str, token: str) -> None:
    actor = require(actor, "connections.manage")
    enc = _fernet().encrypt(token.strip().encode()).decode()
    with db.connect() as conn:
        conn.execute("INSERT INTO oauth_tokens (platform, token_enc, updated_by, updated_at) VALUES (?,?,?,?) "
                     "ON CONFLICT(platform) DO UPDATE SET token_enc=excluded.token_enc, "
                     "updated_by=excluded.updated_by, updated_at=excluded.updated_at",
                     (platform, enc, actor.id, db.now_iso()))
        audit(conn, actor.id, "connection.token_saved", "oauth_token", None, {"platform": platform})


def get_token(platform: str) -> str:
    with db.connect() as conn:
        row = db.one(conn, "SELECT token_enc FROM oauth_tokens WHERE platform = ?", (platform,))
    if row:
        try:
            return _fernet().decrypt(row["token_enc"].encode()).decode()
        except (InvalidToken, TokenError):
            pass
    attr = ENV_FALLBACK.get(platform)
    return getattr(get_settings(), attr, "") if attr else ""


def status() -> dict[str, bool]:
    return {p: bool(get_token(p)) for p in ENV_FALLBACK}
