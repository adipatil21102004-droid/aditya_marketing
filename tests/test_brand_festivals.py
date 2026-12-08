from pathlib import Path

import pytest

from tara.services import brand, festivals, planner

HTML = """<html><head><title>Acme Bakes | Fresh bread daily</title>
<meta name="description" content="Acme Bakes is a neighbourhood bakery in Pune.">
<meta name="theme-color" content="#D97706"><meta property="og:image" content="/logo.png">
<style>.a{color:#7C2D12}.b{color:#7c2d12}</style></head>
<body><h1>Fresh bread daily</h1><h2>Sourdough</h2><h2>Cakes</h2><p>hello@acme.in</p></body></html>"""


def test_extract_signals():
    sig = brand.extract_signals(HTML, "https://acme.in/")
    assert sig["title"].startswith("Acme Bakes")
    assert sig["colors"][0] == "#D97706" and "#7C2D12" in sig["colors"]
    assert sig["logo_url"] == "https://acme.in/logo.png"
    assert "hello@acme.in" in sig["emails"]


def test_setup_from_link_creates_unreviewed_draft(users):
    p = brand.setup_from_link(users["mm"], "https://acme.in/", html=HTML)
    assert p["name"] == "Acme Bakes" and p["reviewed"] == 0
    assert "Sourdough" in p["products"]
    with pytest.raises(brand.BrandError, match="draft"):
        planner.plan_month(users["mm"], "2027-01")


def test_creator_cannot_edit_brand(users):
    from tara.security import PermissionDenied
    with pytest.raises(PermissionDenied):
        brand.setup_from_link(users["cc"], "https://acme.in/", html=HTML)


def test_festival_calendar_covers_2026_2050():
    names = {f["name"] for f in festivals.for_month("2050-08")}
    assert "Independence Day" in names
    assert any(f["name"] == "Diwali" for f in festivals.for_month("2026-11"))
    assert [f["date"] for f in festivals.for_month("2027-10") if f["name"] == "Diwali"] == ["2027-10-29"]
    assert len(festivals.for_month("2040-01")) >= 3


def test_festival_csv_import(tmp_path):
    f = tmp_path / "f.csv"
    f.write_text("date,name,kind,region\n2030-10-26,Diwali,festival,All India\n", encoding="utf-8")
    assert festivals.import_csv(Path(f)) == 1
    assert any(x["name"] == "Diwali" for x in festivals.for_month("2030-10"))
