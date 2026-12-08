import hashlib
import hmac
import json

from tara import db
from tara.ai import providers, router
from tara.integrations import whatsapp
from tara.services import analytics, chat


def test_router_falls_back_in_order(users, monkeypatch):
    monkeypatch.setenv("TARA_OFFLINE", "0")
    monkeypatch.setenv("GEMINI_API_KEY", "g")
    monkeypatch.setenv("OPENAI_API_KEY", "o")
    monkeypatch.setenv("GROQ_API_KEY", "q")

    def boom(*a):
        raise providers.ProviderError("down")

    monkeypatch.setitem(providers.TEXT_PROVIDERS, "gemini", boom)
    monkeypatch.setitem(providers.TEXT_PROVIDERS, "openai", lambda s, p, sy, j: ("hello from openai", "gpt"))
    res = router.text("t", "hi", offline=lambda: "offline")
    assert (res.provider, res.text) == ("openai", "hello from openai")
    with db.connect() as conn:
        log = db.rows(conn, "SELECT provider, ok FROM ai_usage ORDER BY id")
    assert log == [{"provider": "gemini", "ok": 0}, {"provider": "openai", "ok": 1}]


def test_router_invalid_json_moves_on(users, monkeypatch):
    monkeypatch.setenv("TARA_OFFLINE", "0")
    monkeypatch.setenv("GROQ_API_KEY", "q")
    monkeypatch.setitem(providers.TEXT_PROVIDERS, "groq", lambda *a: ("not json", "llama"))
    res = router.text("t", "hi", offline=lambda: '{"a": 1}', want_json=True, validate=router.parse_json)
    assert res.provider == "offline-template" and res.json() == {"a": 1}


def test_router_offline_without_keys(users):
    assert router.available_text_providers() == []
    assert router.text("t", "x", offline=lambda: "ok").provider == "offline-template"


def test_chat_intents():
    assert chat.detect_intent("Plan next month") == "plan_month"
    assert chat.detect_intent("make a Diwali campaign") == "festive_campaign"
    assert chat.detect_intent("make a reel about mocknowai") == "make_reel"
    assert chat.detect_intent("make a post about MirroResume") == "make_post"
    assert chat.detect_intent("run an ad") == "run_ad"
    assert chat.detect_intent("show report") == "show_report"
    assert chat.detect_intent("make drafts for the plan") == "draft_plan"
    assert chat._month_from("plan january 2028") == "2028-01"


def test_chat_creates_drafts_only(users, brand_ready):
    out = chat.handle(users["cc"], "make a post about MirroResume")
    assert out["intent"] == "make_post" and out["image"]
    with db.connect() as conn:
        assert conn.execute("SELECT COUNT(*) FROM publish_log").fetchone()[0] == 0
        assert db.one(conn, "SELECT status FROM content_items")["status"] == "draft"
    denied = chat.handle(users["cc"], "plan next month")
    assert "can't do that" in denied["text"]


def test_chat_plan_and_drafts(users, brand_ready):
    assert "planned" in chat.handle(users["mm"], "plan January 2027")["text"]
    assert "Created drafts" in chat.handle(users["mm"], "make drafts for the plan")["text"]


def test_whatsapp_webhook_leads(users):
    payload = {"entry": [{"changes": [{"value": {
        "contacts": [{"wa_id": "919800000001", "profile": {"name": "Priya"}}],
        "messages": [{"from": "919800000001", "type": "text", "text": {"body": "Price?"},
                      "referral": {"source_id": "ad_1"}}]}}]}]}
    body = json.dumps(payload).encode()
    sig = "sha256=" + hmac.new(b"secret", body, hashlib.sha256).hexdigest()
    assert whatsapp.verify_signature("secret", body, sig)
    assert not whatsapp.verify_signature("secret", body, "sha256=bad")
    assert analytics.ingest_whatsapp(payload) == 1
    leads = analytics.list_leads(users["owner"])
    assert leads[0]["name"] == "Priya" and leads[0]["source"] == "whatsapp_ctwa"
