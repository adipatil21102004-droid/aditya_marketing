"""Settings for TARA, read from the environment (.env).

Secrets live only in .env (see .env.example). Settings are re-read on every
call to ``get_settings()`` so tests can change the environment freely.
"""
from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path

from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parent.parent
load_dotenv(ROOT / ".env", override=False)


def _bool(name: str, default: bool = False) -> bool:
    raw = os.environ.get(name)
    if raw is None or raw.strip() == "":
        return default
    return raw.strip().lower() in {"1", "true", "yes", "on"}


def _str(name: str, default: str = "") -> str:
    return os.environ.get(name, default).strip()


def _list(name: str, default: str) -> list[str]:
    return [p.strip().lower() for p in _str(name, default).split(",") if p.strip()]


@dataclass(frozen=True)
class Settings:
    db_path: Path
    media_dir: Path
    offline: bool
    allow_offline_fallback: bool
    # AI providers
    gemini_api_key: str
    gemini_text_model: str
    gemini_image_model: str
    openai_api_key: str
    openai_text_model: str
    openai_image_model: str
    openai_stt_model: str
    openai_tts_model: str
    groq_api_key: str
    groq_model: str
    stability_api_key: str
    text_providers: list[str]
    image_providers: list[str]
    # Publishing / ads
    publish_mode: str  # dry_run | live
    auto_publish: bool
    ads_mode: str  # dry_run | live
    meta_graph_version: str
    meta_access_token: str
    meta_page_id: str
    meta_page_access_token: str
    meta_ig_user_id: str
    meta_ad_account_id: str
    linkedin_access_token: str
    linkedin_org_urn: str
    linkedin_version: str
    whatsapp_verify_token: str
    whatsapp_app_secret: str
    public_media_base_url: str
    token_encryption_key: str
    # Misc
    session_hours: int
    http_timeout: int
    max_failed_logins: int
    extra: dict = field(default_factory=dict)

    def key_for(self, provider: str) -> str:
        if self.offline:
            return ""
        return {
            "gemini": self.gemini_api_key,
            "openai": self.openai_api_key,
            "groq": self.groq_api_key,
            "stability": self.stability_api_key,
        }.get(provider, "")

    @property
    def live_publishing(self) -> bool:
        return self.publish_mode == "live" and not self.offline

    @property
    def live_ads(self) -> bool:
        return self.ads_mode == "live" and not self.offline


def get_settings() -> Settings:
    db_path = Path(_str("TARA_DB_PATH", str(ROOT / "data" / "tara.db")))
    media_dir = Path(_str("TARA_MEDIA_DIR", str(ROOT / "data" / "media")))
    publish_mode = _str("TARA_PUBLISH_MODE", "dry_run").lower()
    ads_mode = _str("TARA_ADS_MODE", "dry_run").lower()
    return Settings(
        db_path=db_path,
        media_dir=media_dir,
        offline=_bool("TARA_OFFLINE", False),
        allow_offline_fallback=_bool("TARA_ALLOW_OFFLINE_FALLBACK", True),
        gemini_api_key=_str("GEMINI_API_KEY"),
        gemini_text_model=_str("GEMINI_TEXT_MODEL", "gemini-2.5-flash"),
        gemini_image_model=_str("GEMINI_IMAGE_MODEL", "gemini-2.5-flash-image"),
        openai_api_key=_str("OPENAI_API_KEY"),
        openai_text_model=_str("OPENAI_TEXT_MODEL", "gpt-4o-mini"),
        openai_image_model=_str("OPENAI_IMAGE_MODEL", "gpt-image-1"),
        openai_stt_model=_str("OPENAI_STT_MODEL", "whisper-1"),
        openai_tts_model=_str("OPENAI_TTS_MODEL", "gpt-4o-mini-tts"),
        groq_api_key=_str("GROQ_API_KEY"),
        groq_model=_str("GROQ_MODEL", "llama-3.3-70b-versatile"),
        stability_api_key=_str("STABILITY_API_KEY"),
        text_providers=_list("TARA_TEXT_PROVIDERS", "gemini,openai,groq"),
        image_providers=_list("TARA_IMAGE_PROVIDERS", "gemini,openai,stability"),
        publish_mode=publish_mode if publish_mode in {"dry_run", "live"} else "dry_run",
        auto_publish=_bool("TARA_AUTO_PUBLISH", False),
        ads_mode=ads_mode if ads_mode in {"dry_run", "live"} else "dry_run",
        meta_graph_version=_str("META_GRAPH_VERSION", "v23.0"),
        meta_access_token=_str("META_ACCESS_TOKEN"),
        meta_page_id=_str("META_PAGE_ID"),
        meta_page_access_token=_str("META_PAGE_ACCESS_TOKEN"),
        meta_ig_user_id=_str("META_IG_USER_ID"),
        meta_ad_account_id=_str("META_AD_ACCOUNT_ID"),
        linkedin_access_token=_str("LINKEDIN_ACCESS_TOKEN"),
        linkedin_org_urn=_str("LINKEDIN_ORG_URN"),
        linkedin_version=_str("LINKEDIN_VERSION", "202511"),
        whatsapp_verify_token=_str("WHATSAPP_VERIFY_TOKEN"),
        whatsapp_app_secret=_str("WHATSAPP_APP_SECRET"),
        public_media_base_url=_str("PUBLIC_MEDIA_BASE_URL"),
        token_encryption_key=_str("TOKEN_ENCRYPTION_KEY"),
        session_hours=int(_str("TARA_SESSION_HOURS", "12") or 12),
        http_timeout=int(_str("TARA_HTTP_TIMEOUT", "60") or 60),
        max_failed_logins=int(_str("TARA_MAX_FAILED_LOGINS", "5") or 5),
    )
