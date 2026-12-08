"""Meta official APIs: Graph API (Instagram + Facebook Pages publishing, insights)
and Marketing API (ads). Used only in live mode; dry-run never calls these.

Instagram needs the media at a public HTTPS URL (PUBLIC_MEDIA_BASE_URL),
because the Graph API downloads it from there.
"""
from __future__ import annotations

import time
from pathlib import Path

import requests

from ..config import get_settings
from . import tokens


class MetaError(Exception):
    pass


def _base() -> str:
    return f"https://graph.facebook.com/{get_settings().meta_graph_version}"


def _req(method: str, path: str, token: str, **params) -> dict:
    s = get_settings()
    resp = requests.request(method, f"{_base()}/{path.lstrip('/')}", timeout=s.http_timeout,
                            data=params if method == "POST" else None,
                            params={**(params if method == "GET" else {}), "access_token": token})
    try:
        data = resp.json()
    except ValueError:
        data = {"raw": resp.text[:300]}
    if resp.status_code >= 400 or "error" in data:
        raise MetaError(str(data.get("error", data))[:500])
    return data


def public_url(local_path: str) -> str:
    base = get_settings().public_media_base_url.rstrip("/")
    if not base:
        raise MetaError("Set PUBLIC_MEDIA_BASE_URL so Instagram/Facebook can fetch the media file.")
    return f"{base}/{Path(local_path).name}"


# ------------------------------------------------------------ publishing
def publish_instagram(version: dict, caption: str) -> str:
    s = get_settings()
    token = tokens.get_token("meta")
    if not (token and s.meta_ig_user_id):
        raise MetaError("Instagram is not connected (META_ACCESS_TOKEN / META_IG_USER_ID).")
    if version.get("video_path"):
        container = _req("POST", f"{s.meta_ig_user_id}/media", token, media_type="REELS",
                         video_url=public_url(version["video_path"]), caption=caption)
        cid = container["id"]
        for _ in range(30):  # wait for video processing
            st = _req("GET", cid, token, fields="status_code")
            if st.get("status_code") == "FINISHED":
                break
            if st.get("status_code") == "ERROR":
                raise MetaError("Instagram could not process the video.")
            time.sleep(5)
    elif version.get("image_path"):
        cid = _req("POST", f"{s.meta_ig_user_id}/media", token,
                   image_url=public_url(version["image_path"]), caption=caption)["id"]
    else:
        raise MetaError("Instagram posts need an image or video.")
    return _req("POST", f"{s.meta_ig_user_id}/media_publish", token, creation_id=cid)["id"]


def publish_facebook(version: dict, caption: str) -> str:
    s = get_settings()
    token = tokens.get_token("meta_page") or tokens.get_token("meta")
    if not (token and s.meta_page_id):
        raise MetaError("Facebook Page is not connected (META_PAGE_ID / META_PAGE_ACCESS_TOKEN).")
    if version.get("video_path"):
        return _req("POST", f"{s.meta_page_id}/videos", token, file_url=public_url(version["video_path"]),
                    description=caption)["id"]
    if version.get("image_path"):
        return _req("POST", f"{s.meta_page_id}/photos", token, url=public_url(version["image_path"]),
                    caption=caption)["id"]
    return _req("POST", f"{s.meta_page_id}/feed", token, message=caption)["id"]


def instagram_insights(media_id: str) -> dict:
    token = tokens.get_token("meta")
    data = _req("GET", f"{media_id}/insights", token, metric="reach,likes,comments,shares,saved")
    out = {}
    for m in data.get("data", []):
        vals = m.get("values") or [{}]
        out[m["name"]] = vals[0].get("value", 0)
    return {"reach": out.get("reach", 0), "likes": out.get("likes", 0), "comments": out.get("comments", 0),
            "shares": out.get("shares", 0), "saves": out.get("saved", 0)}


# ------------------------------------------------------------ marketing API
def create_paused_ctwa_campaign(name: str, daily_budget_inr: int, audience: dict, primary_text: str,
                                headline: str, image_path: str | None) -> dict:
    """Create campaign -> ad set -> creative -> ad, every object PAUSED. Click-to-WhatsApp."""
    s = get_settings()
    token = tokens.get_token("meta")
    if not (token and s.meta_ad_account_id and s.meta_page_id):
        raise MetaError("Ads need META_ACCESS_TOKEN, META_AD_ACCOUNT_ID and META_PAGE_ID.")
    act = s.meta_ad_account_id if s.meta_ad_account_id.startswith("act_") else f"act_{s.meta_ad_account_id}"
    import json

    camp = _req("POST", f"{act}/campaigns", token, name=name, objective="OUTCOME_ENGAGEMENT",
                status="PAUSED", special_ad_categories="[]")
    targeting = {
        "geo_locations": {"countries": audience.get("countries", ["IN"]),
                          **({"cities": audience["cities"]} if audience.get("cities") else {})},
        "age_min": int(audience.get("age_min", 18)), "age_max": int(audience.get("age_max", 45)),
    }
    adset = _req("POST", f"{act}/adsets", token, name=f"{name} - ad set", campaign_id=camp["id"],
                 daily_budget=str(int(daily_budget_inr) * 100),  # minor units (paise)
                 billing_event="IMPRESSIONS", optimization_goal="CONVERSATIONS",
                 destination_type="WHATSAPP", bid_strategy="LOWEST_COST_WITHOUT_CAP",
                 promoted_object=json.dumps({"page_id": s.meta_page_id}),
                 targeting=json.dumps(targeting), status="PAUSED")
    link_data: dict = {"message": primary_text, "name": headline, "link": "https://api.whatsapp.com/send",
                       "call_to_action": {"type": "WHATSAPP_MESSAGE", "value": {"app_destination": "WHATSAPP"}}}
    if image_path:
        with open(image_path, "rb") as fh:
            up = requests.post(f"{_base()}/{act}/adimages", params={"access_token": token},
                               files={"filename": fh}, timeout=s.http_timeout).json()
        images = up.get("images") or {}
        if images:
            link_data["image_hash"] = next(iter(images.values()))["hash"]
    creative = _req("POST", f"{act}/adcreatives", token, name=f"{name} - creative",
                    object_story_spec=json.dumps({"page_id": s.meta_page_id, "link_data": link_data}))
    ad = _req("POST", f"{act}/ads", token, name=f"{name} - ad", adset_id=adset["id"],
              creative=json.dumps({"creative_id": creative["id"]}), status="PAUSED")
    return {"campaign_id": camp["id"], "adset_id": adset["id"], "creative_id": creative["id"], "ad_id": ad["id"]}


def set_status(object_ids: list[str], status: str) -> None:
    token = tokens.get_token("meta")
    for oid in object_ids:
        if oid:
            _req("POST", oid, token, status=status)


def campaign_insights(campaign_id: str) -> dict:
    token = tokens.get_token("meta")
    data = _req("GET", f"{campaign_id}/insights", token, fields="spend,reach,impressions,clicks,actions",
                date_preset="maximum")
    row = (data.get("data") or [{}])[0]
    leads = sum(int(a.get("value", 0)) for a in row.get("actions", [])
                if "messaging_conversation_started" in a.get("action_type", "") or a.get("action_type") == "lead")
    return {"spend_inr": float(row.get("spend", 0)), "reach": int(row.get("reach", 0)),
            "impressions": int(row.get("impressions", 0)), "clicks": int(row.get("clicks", 0)), "leads": leads}
