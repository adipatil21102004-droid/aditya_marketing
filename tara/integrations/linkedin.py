"""LinkedIn official Posts API (organization page posts). Live mode only."""
from __future__ import annotations

import requests

from ..config import get_settings
from . import tokens


class LinkedInError(Exception):
    pass


def _headers(token: str) -> dict:
    return {"Authorization": f"Bearer {token}", "LinkedIn-Version": get_settings().linkedin_version,
            "X-Restli-Protocol-Version": "2.0.0", "Content-Type": "application/json"}


def _upload_image(token: str, owner: str, path: str) -> str:
    s = get_settings()
    init = requests.post("https://api.linkedin.com/rest/images?action=initializeUpload", headers=_headers(token),
                         json={"initializeUploadRequest": {"owner": owner}}, timeout=s.http_timeout)
    if init.status_code >= 400:
        raise LinkedInError(f"image init HTTP {init.status_code}: {init.text[:200]}")
    val = init.json()["value"]
    with open(path, "rb") as fh:
        up = requests.put(val["uploadUrl"], data=fh.read(), headers={"Authorization": f"Bearer {token}"},
                          timeout=s.http_timeout)
    if up.status_code >= 400:
        raise LinkedInError(f"image upload HTTP {up.status_code}")
    return val["image"]


def publish(version: dict, text: str) -> str:
    s = get_settings()
    token = tokens.get_token("linkedin")
    if not (token and s.linkedin_org_urn):
        raise LinkedInError("LinkedIn is not connected (LINKEDIN_ACCESS_TOKEN / LINKEDIN_ORG_URN).")
    body: dict = {
        "author": s.linkedin_org_urn, "commentary": text, "visibility": "PUBLIC",
        "distribution": {"feedDistribution": "MAIN_FEED", "targetEntities": [], "thirdPartyDistributionChannels": []},
        "lifecycleState": "PUBLISHED", "isReshareDisabledByAuthor": False,
    }
    if version.get("image_path"):
        body["content"] = {"media": {"id": _upload_image(token, s.linkedin_org_urn, version["image_path"])}}
    resp = requests.post("https://api.linkedin.com/rest/posts", headers=_headers(token), json=body,
                         timeout=s.http_timeout)
    if resp.status_code >= 400:
        raise LinkedInError(f"post HTTP {resp.status_code}: {resp.text[:300]}")
    return resp.headers.get("x-restli-id", "")
