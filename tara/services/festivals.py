"""Indian festival and marketing-day calendar, 2026-2050.

* Fixed-date observances (Republic Day, Independence Day, Christmas, ...) are
  generated for every year 2026-2050.
* Lunar/regional festivals (Holi, Diwali, Eid, ...) move every year. Exact
  dates for 2026 and 2027 are built in (sources: bankbazaar.com 2026 Hindu
  festival list, officeholidays.com India 2027). Later years can be loaded
  from a CSV (date,name,kind,region) with ``python cli.py import-festivals``
  or from ``data/festivals_extra.csv`` on start-up. Islamic dates depend on
  moon sighting and may shift by a day.
"""
from __future__ import annotations

import csv
from datetime import date
from pathlib import Path

from .. import db
from ..config import ROOT

FIRST_YEAR, LAST_YEAR = 2026, 2050

FIXED = [
    ("01-01", "New Year's Day", "observance"),
    ("01-12", "National Youth Day (Swami Vivekananda Jayanti)", "observance"),
    ("01-26", "Republic Day", "national"),
    ("02-14", "Valentine's Day", "observance"),
    ("03-08", "International Women's Day", "observance"),
    ("03-15", "World Consumer Rights Day", "observance"),
    ("04-14", "Ambedkar Jayanti", "national"),
    ("05-01", "Labour Day / Maharashtra Day", "observance"),
    ("06-05", "World Environment Day", "observance"),
    ("06-21", "International Yoga Day", "observance"),
    ("07-01", "National Doctors' Day", "observance"),
    ("07-15", "World Youth Skills Day", "observance"),
    ("08-12", "International Youth Day", "observance"),
    ("08-15", "Independence Day", "national"),
    ("09-05", "Teachers' Day", "observance"),
    ("09-15", "Engineers' Day", "observance"),
    ("10-02", "Gandhi Jayanti", "national"),
    ("11-01", "Kannada Rajyotsava", "regional"),
    ("11-14", "Children's Day", "observance"),
    ("12-25", "Christmas", "festival"),
    ("12-31", "New Year's Eve", "observance"),
]

LUNAR = [
    # 2026
    ("2026-01-14", "Makar Sankranti / Pongal"), ("2026-01-23", "Vasant Panchami"),
    ("2026-02-15", "Maha Shivaratri"), ("2026-03-04", "Holi"), ("2026-03-19", "Ugadi / Gudi Padwa"),
    ("2026-03-21", "Eid al-Fitr"), ("2026-03-26", "Ram Navami"), ("2026-04-03", "Good Friday"),
    ("2026-04-14", "Baisakhi / Vishu / Tamil New Year"), ("2026-04-19", "Akshaya Tritiya"),
    ("2026-05-01", "Buddha Purnima"), ("2026-05-27", "Eid al-Adha (Bakrid)"),
    ("2026-07-29", "Guru Purnima"), ("2026-08-26", "Onam"), ("2026-08-28", "Raksha Bandhan"),
    ("2026-09-04", "Janmashtami"), ("2026-09-14", "Ganesh Chaturthi"),
    ("2026-10-11", "Navratri begins"), ("2026-10-20", "Dussehra"), ("2026-10-29", "Karva Chauth"),
    ("2026-11-06", "Dhanteras"), ("2026-11-08", "Diwali"), ("2026-11-11", "Bhai Dooj"),
    ("2026-11-15", "Chhath Puja"), ("2026-11-24", "Guru Nanak Jayanti"),
    # 2027
    ("2027-01-14", "Makar Sankranti"), ("2027-01-15", "Pongal"), ("2027-02-11", "Vasant Panchami"),
    ("2027-03-06", "Maha Shivaratri"), ("2027-03-10", "Eid al-Fitr"), ("2027-03-22", "Holi"),
    ("2027-03-26", "Good Friday"), ("2027-04-07", "Ugadi / Gudi Padwa"),
    ("2027-04-14", "Baisakhi / Tamil New Year"), ("2027-04-15", "Ram Navami"),
    ("2027-05-17", "Eid al-Adha (Bakrid)"), ("2027-05-20", "Buddha Purnima"),
    ("2027-08-17", "Raksha Bandhan"), ("2027-08-25", "Janmashtami"), ("2027-09-04", "Ganesh Chaturthi"),
    ("2027-09-12", "Onam (Thiruvonam)"), ("2027-10-09", "Dussehra"), ("2027-10-29", "Diwali"),
    ("2027-10-31", "Bhai Dooj"), ("2027-11-04", "Chhath Puja"), ("2027-11-14", "Guru Nanak Jayanti"),
]


def _all_builtin() -> list[tuple[str, str, str, str]]:
    out = []
    for year in range(FIRST_YEAR, LAST_YEAR + 1):
        for md, name, kind in FIXED:
            region = "Karnataka" if kind == "regional" else "All India"
            out.append((f"{year}-{md}", name, kind, region))
    out += [(d, n, "festival", "All India") for d, n in LUNAR]
    return out


def ensure_seeded() -> None:
    with db.connect() as conn:
        count = conn.execute("SELECT COUNT(*) FROM festivals").fetchone()[0]
        if count == 0:
            conn.executemany(
                "INSERT OR IGNORE INTO festivals (date, name, kind, region) VALUES (?,?,?,?)", _all_builtin()
            )
    extra = ROOT / "data" / "festivals_extra.csv"
    if extra.exists():
        import_csv(extra)


def import_csv(path: Path) -> int:
    added = 0
    with open(path, newline="", encoding="utf-8") as fh, db.connect() as conn:
        for row in csv.DictReader(fh):
            d = (row.get("date") or "").strip()
            name = (row.get("name") or "").strip()
            if not d or not name:
                continue
            date.fromisoformat(d)  # validate
            cur = conn.execute(
                "INSERT OR IGNORE INTO festivals (date, name, kind, region) VALUES (?,?,?,?)",
                (d, name, (row.get("kind") or "festival").strip(), (row.get("region") or "All India").strip()),
            )
            added += cur.rowcount
    return added


def for_month(month: str) -> list[dict]:
    """month = 'YYYY-MM'"""
    with db.connect() as conn:
        return db.rows(conn, "SELECT date, name, kind, region FROM festivals WHERE substr(date,1,7) = ? "
                             "ORDER BY date", (month,))


def between(start: str, end: str) -> list[dict]:
    with db.connect() as conn:
        return db.rows(conn, "SELECT date, name, kind, region FROM festivals WHERE date BETWEEN ? AND ? "
                             "ORDER BY date", (start, end))


def upcoming(today: date | None = None, days: int = 45) -> list[dict]:
    from datetime import timedelta

    today = today or date.today()
    return between(today.isoformat(), (today + timedelta(days=days)).isoformat())
