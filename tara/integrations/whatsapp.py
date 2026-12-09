"""WhatsApp Business Cloud API webhook parsing (leads from click-to-WhatsApp ads).

Aditya only records the lead. It never sends replies (no customer-handling agent).
"""
from __future__ import annotations

import hashlib
import hmac


def verify_signature(app_secret: str, body: bytes, header: str | None) -> bool:
    if not app_secret or not header or not header.startswith("sha256="):
        return False
    expected = hmac.new(app_secret.encode(), body, hashlib.sha256).hexdigest()
    return hmac.compare_digest(expected, header.split("=", 1)[1])


def parse_leads(payload: dict) -> list[dict]:
    """Extract (name, phone, message, ad referral) from a Cloud API 'messages' webhook."""
    out = []
    for entry in payload.get("entry", []):
        for change in entry.get("changes", []):
            value = change.get("value", {})
            names = {c.get("wa_id"): c.get("profile", {}).get("name") for c in value.get("contacts", [])}
            for msg in value.get("messages", []):
                ref = msg.get("referral") or {}
                out.append({
                    "phone": msg.get("from"),
                    "name": names.get(msg.get("from")),
                    "message": (msg.get("text") or {}).get("body", f"[{msg.get('type', 'message')}]"),
                    "ad_id": ref.get("source_id"),
                    "source": "whatsapp_ctwa" if ref else "whatsapp",
                })
    return out
