"""AI Provider Router: Gemini -> OpenAI -> Groq (text), Gemini -> OpenAI -> Stability (images).

Tries each configured provider whose key is present, logs every attempt
(provider, model, latency, success, rough cost) in ``ai_usage``, and falls
back to the next one. If none are available or all fail, it uses the
caller's offline template (built-in, no network) so the app keeps working
without API keys.
"""
from __future__ import annotations

import json
import re
import time
from dataclasses import dataclass
from typing import Any, Callable

from .. import db
from ..config import get_settings
from . import providers
from .providers import ProviderError

# Very rough per-call estimates for the usage log (USD). Not billing data.
EST_COST = {"gemini": 0.0005, "openai": 0.001, "groq": 0.0003, "stability": 0.03,
            "gemini-image": 0.039, "openai-image": 0.04}

SYSTEM_PROMPT = (
    "You are Aditya, the AI digital marketing assistant for a small business. "
    "You only plan and draft marketing content; you never publish or reply to customers. "
    "Follow the brand profile, tone and banned words exactly. Be concise and practical."
)


@dataclass
class AIResult:
    text: str
    provider: str
    model: str

    def json(self) -> Any:
        return parse_json(self.text)


@dataclass
class ImageResult:
    data: bytes | None
    provider: str
    model: str


def parse_json(text: str) -> Any:
    text = text.strip()
    fence = re.search(r"```(?:json)?\s*(.*?)```", text, re.S)
    if fence:
        text = fence.group(1).strip()
    try:
        return json.loads(text)
    except ValueError:
        m = re.search(r"(\{.*\}|\[.*\])", text, re.S)
        if m:
            return json.loads(m.group(1))
        raise


def _log(task: str, provider: str, model: str, ok: bool, started: float, error: str | None = None,
         cost_key: str | None = None) -> None:
    with db.connect() as conn:
        conn.execute(
            "INSERT INTO ai_usage (ts, task, provider, model, ok, latency_ms, est_cost_usd, error) "
            "VALUES (?,?,?,?,?,?,?,?)",
            (db.now_iso(), task, provider, model, 1 if ok else 0, int((time.time() - started) * 1000),
             EST_COST.get(cost_key or provider, 0) if ok else 0, (error or "")[:500] or None),
        )


def available_text_providers() -> list[str]:
    s = get_settings()
    return [p for p in s.text_providers if p in providers.TEXT_PROVIDERS and s.key_for(p)]


def available_image_providers() -> list[str]:
    s = get_settings()
    return [p for p in s.image_providers if p in providers.IMAGE_PROVIDERS and s.key_for(p)]


def text(task: str, prompt: str, *, offline: Callable[[], str], want_json: bool = False,
         validate: Callable[[str], Any] | None = None, system: str = SYSTEM_PROMPT) -> AIResult:
    """Generate text with fallback. ``validate`` may raise to reject a response."""
    s = get_settings()
    for name in available_text_providers():
        started = time.time()
        try:
            out, model = providers.TEXT_PROVIDERS[name](s, prompt, system, want_json)
            if validate:
                validate(out)
            _log(task, name, model, True, started)
            return AIResult(out, name, model)
        except (ProviderError, ValueError, KeyError, TypeError, OSError) as exc:
            _log(task, name, "", False, started, str(exc))
            continue
    if not s.allow_offline_fallback and available_text_providers():
        raise ProviderError("All AI providers failed and offline fallback is disabled.")
    started = time.time()
    out = offline()
    _log(task, "offline-template", "built-in", True, started)
    return AIResult(out, "offline-template", "built-in")


def image(task: str, prompt: str, aspect: str = "1:1") -> ImageResult:
    """Return generated image bytes, or ``data=None`` meaning the caller should draw offline."""
    s = get_settings()
    for name in available_image_providers():
        started = time.time()
        try:
            data, model = providers.IMAGE_PROVIDERS[name](s, prompt, aspect)
            _log(task, name, model, True, started, cost_key=f"{name}-image" if name != "stability" else name)
            return ImageResult(data, name, model)
        except (ProviderError, OSError, ValueError) as exc:
            _log(task, name, "", False, started, str(exc))
    started = time.time()
    _log(task, "offline-pillow", "built-in", True, started)
    return ImageResult(None, "offline-pillow", "built-in")


def usage_summary() -> list[dict]:
    with db.connect() as conn:
        return db.rows(
            conn,
            "SELECT provider, COUNT(*) AS calls, SUM(ok) AS ok, ROUND(AVG(latency_ms)) AS avg_ms, "
            "ROUND(SUM(est_cost_usd), 4) AS est_cost_usd FROM ai_usage GROUP BY provider ORDER BY calls DESC",
        )
