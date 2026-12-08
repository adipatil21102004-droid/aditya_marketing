"""Real AI provider clients (official REST APIs only).

Each function raises ``ProviderError`` on any failure so the router can fall
back to the next provider. They are only called when the matching API key is
set in .env.
"""
from __future__ import annotations

import base64

import requests

from ..config import Settings


class ProviderError(Exception):
    pass


def _check(resp: requests.Response, provider: str) -> dict:
    if resp.status_code >= 400:
        raise ProviderError(f"{provider} HTTP {resp.status_code}: {resp.text[:300]}")
    try:
        return resp.json()
    except ValueError as exc:
        raise ProviderError(f"{provider} returned non-JSON") from exc


# ---------------------------------------------------------------- text
def gemini_text(s: Settings, prompt: str, system: str, want_json: bool) -> tuple[str, str]:
    url = f"https://generativelanguage.googleapis.com/v1beta/models/{s.gemini_text_model}:generateContent"
    body: dict = {
        "contents": [{"role": "user", "parts": [{"text": prompt}]}],
        "systemInstruction": {"parts": [{"text": system}]},
        "generationConfig": {"temperature": 0.7},
    }
    if want_json:
        body["generationConfig"]["responseMimeType"] = "application/json"
    resp = requests.post(url, json=body, timeout=s.http_timeout,
                         headers={"x-goog-api-key": s.gemini_api_key})
    data = _check(resp, "gemini")
    try:
        parts = data["candidates"][0]["content"]["parts"]
        return "".join(p.get("text", "") for p in parts), s.gemini_text_model
    except (KeyError, IndexError) as exc:
        raise ProviderError(f"gemini: unexpected response {str(data)[:200]}") from exc


def _openai_compatible(base: str, key: str, model: str, prompt: str, system: str,
                       want_json: bool, timeout: int, name: str) -> tuple[str, str]:
    body: dict = {
        "model": model,
        "messages": [{"role": "system", "content": system}, {"role": "user", "content": prompt}],
        "temperature": 0.7,
    }
    if want_json:
        body["response_format"] = {"type": "json_object"}
    resp = requests.post(f"{base}/chat/completions", json=body, timeout=timeout,
                         headers={"Authorization": f"Bearer {key}"})
    data = _check(resp, name)
    try:
        return data["choices"][0]["message"]["content"], model
    except (KeyError, IndexError) as exc:
        raise ProviderError(f"{name}: unexpected response") from exc


def openai_text(s: Settings, prompt: str, system: str, want_json: bool) -> tuple[str, str]:
    return _openai_compatible("https://api.openai.com/v1", s.openai_api_key, s.openai_text_model,
                              prompt, system, want_json, s.http_timeout, "openai")


def groq_text(s: Settings, prompt: str, system: str, want_json: bool) -> tuple[str, str]:
    return _openai_compatible("https://api.groq.com/openai/v1", s.groq_api_key, s.groq_model,
                              prompt, system, want_json, s.http_timeout, "groq")


TEXT_PROVIDERS = {"gemini": gemini_text, "openai": openai_text, "groq": groq_text}


# ---------------------------------------------------------------- images
def gemini_image(s: Settings, prompt: str, aspect: str) -> tuple[bytes, str]:
    url = f"https://generativelanguage.googleapis.com/v1beta/models/{s.gemini_image_model}:generateContent"
    body = {
        "contents": [{"parts": [{"text": prompt}]}],
        "generationConfig": {"responseModalities": ["IMAGE"], "imageConfig": {"aspectRatio": aspect}},
    }
    resp = requests.post(url, json=body, timeout=s.http_timeout * 2,
                         headers={"x-goog-api-key": s.gemini_api_key})
    data = _check(resp, "gemini-image")
    for cand in data.get("candidates", []):
        for part in cand.get("content", {}).get("parts", []):
            inline = part.get("inlineData") or part.get("inline_data")
            if inline and inline.get("data"):
                return base64.b64decode(inline["data"]), s.gemini_image_model
    raise ProviderError("gemini-image: no image in response")


def openai_image(s: Settings, prompt: str, aspect: str) -> tuple[bytes, str]:
    size = {"1:1": "1024x1024", "9:16": "1024x1536", "4:5": "1024x1536", "16:9": "1536x1024"}.get(aspect, "1024x1024")
    resp = requests.post(
        "https://api.openai.com/v1/images/generations",
        json={"model": s.openai_image_model, "prompt": prompt, "size": size, "n": 1},
        headers={"Authorization": f"Bearer {s.openai_api_key}"},
        timeout=s.http_timeout * 2,
    )
    data = _check(resp, "openai-image")
    try:
        item = data["data"][0]
    except (KeyError, IndexError) as exc:
        raise ProviderError("openai-image: no image") from exc
    if item.get("b64_json"):
        return base64.b64decode(item["b64_json"]), s.openai_image_model
    if item.get("url"):
        img = requests.get(item["url"], timeout=s.http_timeout)
        if img.ok:
            return img.content, s.openai_image_model
    raise ProviderError("openai-image: empty image")


def stability_image(s: Settings, prompt: str, aspect: str) -> tuple[bytes, str]:
    resp = requests.post(
        "https://api.stability.ai/v2beta/stable-image/generate/core",
        headers={"Authorization": f"Bearer {s.stability_api_key}", "Accept": "image/*"},
        files={"none": ("", "")},
        data={"prompt": prompt, "aspect_ratio": aspect, "output_format": "png"},
        timeout=s.http_timeout * 2,
    )
    if resp.status_code >= 400:
        raise ProviderError(f"stability HTTP {resp.status_code}: {resp.text[:300]}")
    return resp.content, "stable-image-core"


IMAGE_PROVIDERS = {"gemini": gemini_image, "openai": openai_image, "stability": stability_image}


# ---------------------------------------------------------------- speech
def transcribe_gemini(s: Settings, audio: bytes, mime: str) -> str:
    url = f"https://generativelanguage.googleapis.com/v1beta/models/{s.gemini_text_model}:generateContent"
    body = {"contents": [{"parts": [
        {"text": "Transcribe this voice note exactly. Return only the transcript."},
        {"inlineData": {"mimeType": mime, "data": base64.b64encode(audio).decode()}},
    ]}]}
    resp = requests.post(url, json=body, timeout=s.http_timeout,
                         headers={"x-goog-api-key": s.gemini_api_key})
    data = _check(resp, "gemini-stt")
    try:
        return "".join(p.get("text", "") for p in data["candidates"][0]["content"]["parts"]).strip()
    except (KeyError, IndexError) as exc:
        raise ProviderError("gemini-stt: unexpected response") from exc


def transcribe_openai(s: Settings, audio: bytes, mime: str) -> str:
    ext = "wav" if "wav" in mime else "webm" if "webm" in mime else "mp3"
    resp = requests.post(
        "https://api.openai.com/v1/audio/transcriptions",
        headers={"Authorization": f"Bearer {s.openai_api_key}"},
        files={"file": (f"voice.{ext}", audio, mime)},
        data={"model": s.openai_stt_model},
        timeout=s.http_timeout,
    )
    return _check(resp, "openai-stt").get("text", "").strip()


def tts_openai(s: Settings, text: str) -> bytes:
    resp = requests.post(
        "https://api.openai.com/v1/audio/speech",
        headers={"Authorization": f"Bearer {s.openai_api_key}"},
        json={"model": s.openai_tts_model, "voice": "alloy", "input": text, "response_format": "mp3"},
        timeout=s.http_timeout,
    )
    if resp.status_code >= 400:
        raise ProviderError(f"openai-tts HTTP {resp.status_code}")
    return resp.content
