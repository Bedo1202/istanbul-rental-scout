"""Listing panel (data/reports/panel.html)."""

import json
import re
from datetime import datetime

import pytest

import build_panel
import main
from database import db_manager
from models.listing import Listing
from notifications import panel
from notifications.panel import panel_rows, render_panel, safe_url, write_panel


PROFILE = {
    "rooms": "2+1",
    "furnished": True,
    "furnished_required": False,
    "budget": {"min": 20000, "max": 40000, "unfurnished_max": 35000},
    "locations": ["Pendik"],
    "transport": {"maximum_walking_minutes": 15},
    "scoring": {"price": 35, "location": 30, "transport": 20,
                "building": 10, "listing_quality": 5, "furnished": 15},
}


def listing(listing_id, **extra):
    return dict({
        "id": listing_id, "source": "emlakjet", "title": f"Daire {listing_id}",
        "price": 33000, "district": "Pendik", "neighborhood": "Kurtköy",
        "room_type": "2+1", "furnished": 1, "building_age": 5,
        "metro_walking_minutes": 5, "nearest_station": "Pendik (M4)",
        "listing_url": f"https://example.com/{listing_id}",
        "created_at": "2026-12-07 17:00:00",
        "last_seen_at": "2026-12-07 17:00:00",
    }, **extra)


def rows_by_id(rows):
    return {row["id"]: row for row in rows}


def embedded_data(page):
    match = re.search(
        r'<script id="panel-data" type="application/json">(.*?)</script>',
        page, re.S
    )
    return json.loads(match.group(1))


# ---------------------------------------------------------------------------
# Rows
# ---------------------------------------------------------------------------

def test_rows_have_status_and_turkish_reasons():

    rows = rows_by_id(panel_rows([
        listing(1),
        listing(2, metro_walking_minutes=None, nearest_station=None),
        listing(3, metro_walking_minutes=25),
        listing(4, furnished=0, price=38000, title="Eşyasız"),
    ], PROFILE))

    assert rows[1]["status"] == "match"
    assert rows[1]["reasons"] == []
    assert rows[2]["status"] == "check"
    assert rows[2]["reasons"] == ["Metro mesafesi bilinmiyor"]
    assert rows[3]["status"] == "rejected"
    assert rows[3]["reasons"] == ["Metroya uzak"]
    assert rows[4]["reasons"] == ["Eşyasız için fiyat yüksek"]
    assert rows[4]["furnished"] is False


def test_every_filter_reason_has_a_translation():

    source = (
        panel.__file__.replace("notifications\\panel.py", "")
        .replace("notifications/panel.py", "")
    )
    with open(source + "analysis/filter_engine.py", encoding="utf-8") as f:
        reasons = set(re.findall(r'reasons\.append\("([^"]+)"\)', f.read()))

    assert reasons and reasons <= set(panel.REASONS_TR)


def test_copies_are_shown_once():

    rows = panel_rows(
        [listing(1, title="Aynı"), listing(2, title="Aynı")], PROFILE
    )

    assert [row["id"] for row in rows] == [1]
    assert rows[0]["copies"] == ["https://example.com/2"]


def test_previous_price_and_history():

    history = {1: [["2026-12-01 10:00:00", 38000],
                   ["2026-12-05 10:00:00", 33000]]}

    [row] = panel_rows([listing(1)], PROFILE, history=history,
                       notified={1: "2026-12-02 17:00:00"})

    assert row["previous_price"] == 38000
    assert row["history"] == history[1]
    assert row["notified"] == "2026-12-02 17:00:00"


def test_best_score_first_within_a_status():

    rows = panel_rows([
        listing(1, price=39000, title="A"),
        listing(2, price=25000, title="B"),
    ], PROFILE)

    assert [row["id"] for row in rows] == [2, 1]


@pytest.mark.parametrize("url, shown", [
    ("https://x/1", "https://x/1"),
    ("HTTP://x/1", "HTTP://x/1"),
    ("javascript:alert(1)", ""),
    (None, ""),
])
def test_only_http_links(url, shown):

    assert safe_url(url) == shown


# ---------------------------------------------------------------------------
# Page
# ---------------------------------------------------------------------------

def test_embedded_data_cannot_break_out_of_the_script():

    evil = '</script><script>alert(1)</script> & <!--'
    page = render_panel(
        panel_rows([listing(1, title=evil)], PROFILE),
        datetime(2026, 12, 7, 20, 0)
    )

    assert "<script>alert(1)" not in page
    assert page.count("</script>") == 2

    # The embedded JSON holds no raw <, > or & at all (also no "<!--").
    raw_json = page.split('type="application/json">', 1)[1].split(
        "</script>", 1
    )[0]
    assert not set("<>&") & set(raw_json)
    assert embedded_data(page)["rows"][0]["title"] == evil


def test_page_is_self_contained():

    page = render_panel([], datetime(2026, 12, 7, 20, 0))

    # No external scripts, styles, fonts or images.
    assert not re.search(r'<(script|link|img)[^>]+(src|href)=', page)
    assert "@import" not in page
    assert "__DATA__" not in page
    assert embedded_data(page)["generated"] == "2026-12-07 20:00"


def test_data_is_inserted_with_textcontent_only():

    script = panel.PANEL_TEMPLATE.split('<script>', 1)[1]

    assert "innerHTML" not in script
    assert "insertAdjacentHTML" not in script
    assert "document.write" not in script


# ---------------------------------------------------------------------------
# Writing
# ---------------------------------------------------------------------------

def save(listing_id, **extra):
    fields = dict(
        source="emlakjet", source_listing_id=listing_id,
        title=f"Pendik 2+1 Daire {listing_id}", price=33000,
        district="Pendik", neighborhood="Kurtköy", room_type="2+1",
        furnished=True, building_age=5, metro_walking_minutes=5,
        listing_url=f"https://example.com/{listing_id}",
    )
    fields.update(extra)
    db_manager.save_listing(Listing(**fields))


@pytest.fixture
def env(tmp_path, monkeypatch):
    monkeypatch.setattr(main, "DATA_SOURCES", [])
    monkeypatch.setattr(main, "REPORTS_DIR", tmp_path / "reports")
    monkeypatch.setattr(main, "load_search_profile", lambda: dict(PROFILE))
    db_manager.initialize_database()
    return tmp_path / "reports"


def test_write_panel_is_atomic(env):

    save("1")
    path = write_panel(db_manager.get_all_listings(), PROFILE, env)

    assert path == env / "panel.html"
    assert not list(env.glob("*.part"))
    assert embedded_data(path.read_text(encoding="utf-8"))["rows"][0]["id"] == 1


def test_daily_run_writes_panel_with_notification_time(env):

    save("1")

    assert main.main(["--write-report"]) == 0

    data = embedded_data((env / "panel.html").read_text(encoding="utf-8"))
    [row] = data["rows"]
    assert row["status"] == "match"
    assert row["notified"] is not None       # reported in this run


def test_dry_run_writes_no_panel(env):

    save("1")

    assert main.main([]) == 0

    assert not (env / "panel.html").exists()


def test_panel_failure_does_not_fail_the_run(env, monkeypatch, capsys):

    save("1")

    def broken(*args, **kwargs):
        raise RuntimeError("disk full")

    monkeypatch.setattr(main, "write_panel", broken)

    assert main.main(["--write-report"]) == 0
    assert "PANEL_FAILED: RuntimeError: disk full" in capsys.readouterr().out
    assert list(env.glob("rapor-*.txt"))


def test_build_panel_cli_changes_nothing_else(env, capsys):

    save("1")

    assert build_panel.run() == 0

    assert (env / "panel.html").exists()
    assert not list(env.glob("rapor-*"))
    assert "Panel written" in capsys.readouterr().out
