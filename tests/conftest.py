import os
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

PW = "TestPassword123"

# Make sure no real keys from a developer's .env are used in tests.
for k in ("GEMINI_API_KEY", "OPENAI_API_KEY", "GROQ_API_KEY", "STABILITY_API_KEY", "META_ACCESS_TOKEN",
          "LINKEDIN_ACCESS_TOKEN"):
    os.environ[k] = ""


@pytest.fixture(autouse=True)
def env(tmp_path, monkeypatch):
    monkeypatch.setenv("TARA_DB_PATH", str(tmp_path / "tara.db"))
    monkeypatch.setenv("TARA_MEDIA_DIR", str(tmp_path / "media"))
    monkeypatch.setenv("TARA_OFFLINE", "1")
    monkeypatch.setenv("TARA_PUBLISH_MODE", "dry_run")
    monkeypatch.setenv("TARA_ADS_MODE", "dry_run")
    monkeypatch.setenv("TARA_AUTO_PUBLISH", "false")
    from tara import db
    db.init_db()
    yield


@pytest.fixture
def users():
    from tara import db
    from tara.security import User, create_owner, create_user

    oid = create_owner("owner@test.in", "Owner", PW)
    with db.connect() as conn:
        r = db.one(conn, "SELECT * FROM users WHERE id = ?", (oid,))
    owner = User(r["id"], r["email"], r["name"], r["role"])
    out = {"owner": owner}
    for role, email in [("ADMIN", "admin@test.in"), ("MARKETING_MANAGER", "mm@test.in"),
                        ("CONTENT_CREATOR", "cc@test.in"), ("APPROVER", "ap@test.in"),
                        ("APPROVER", "ap2@test.in")]:
        uid = create_user(owner, email, email.split("@")[0], role, PW)
        out[email.split("@")[0]] = User(uid, email, email.split("@")[0], role)
    return out


@pytest.fixture
def brand_ready(users):
    from tara.demo import BRIHAT_PROFILE
    from tara.services import brand

    brand.save_profile(users["owner"], BRIHAT_PROFILE, reviewed=True)
    return brand.get_profile()


@pytest.fixture
def approved_item(users, brand_ready):
    """An image item created by the creator and approved by an approver."""
    from tara.services import creative, review

    iid = creative.create_item(users["cc"], "instagram", "image", "MirroResume in ten minutes", on="2027-01-04")
    creative.create_draft(users["cc"], iid)
    review.submit_for_review(users["cc"], iid)
    review.approve(users["ap"], iid, review.get_item(iid)["current_version_id"])
    return iid
