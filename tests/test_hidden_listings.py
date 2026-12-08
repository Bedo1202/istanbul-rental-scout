"""Deleting listings from the panel (hidden_listings, panel_server)."""

import http.client
import json
import re
import socket
import threading
from datetime import datetime
from http.server import ThreadingHTTPServer

import pytest

import main
import panel_server
from database import db_manager
from models.listing import Listing
from notifications.panel import panel_rows, render_panel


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


def ids(listings):
    return [listing["source_listing_id"] for listing in listings]


def embedded_data(page):
    match = re.search(
        r'<script id="panel-data" type="application/json">(.*?)</script>',
        page, re.S
    )
    return json.loads(match.group(1))


@pytest.fixture
def env(tmp_path, monkeypatch):
    monkeypatch.setattr(main, "DATA_SOURCES", [])
    monkeypatch.setattr(main, "REPORTS_DIR", tmp_path / "reports")
    monkeypatch.setattr(main, "load_search_profile", lambda: dict(PROFILE))
    db_manager.initialize_database()
    return tmp_path / "reports"


# ---------------------------------------------------------------------------
# Database
# ---------------------------------------------------------------------------

def test_hidden_listings_are_left_out_by_default(env):

    save("1")
    save("2")
    [first, _] = db_manager.get_all_listings()

    assert db_manager.set_hidden([first["id"]]) == 1

    assert ids(db_manager.get_all_listings()) == ["2"]
    assert ids(db_manager.get_all_listings(hidden=True)) == ["1"]
    assert ids(db_manager.get_all_listings(hidden=None)) == ["1", "2"]


def test_hiding_twice_and_unknown_ids_change_nothing(env):

    save("1")
    [row] = db_manager.get_all_listings()

    assert db_manager.set_hidden([row["id"], row["id"]]) == 1
    assert db_manager.set_hidden([row["id"]]) == 0
    assert db_manager.set_hidden([999]) == 0


def test_undo_brings_listing_back(env):

    save("1")
    [row] = db_manager.get_all_listings()
    db_manager.set_hidden([row["id"]])

    assert db_manager.set_hidden([row["id"]], hidden=False) == 1
    assert ids(db_manager.get_all_listings()) == ["1"]


def test_hidden_listing_stays_hidden_after_next_import(env):

    save("1")
    [row] = db_manager.get_all_listings()
    db_manager.set_hidden([row["id"]])

    save("1", price=30000)    # seen again, cheaper

    assert db_manager.get_all_listings() == []


# ---------------------------------------------------------------------------
# Daily run
# ---------------------------------------------------------------------------

def test_hidden_listing_is_not_reported_but_kept_in_panel(env, capsys):

    save("1")
    save("2")
    [first, _] = db_manager.get_all_listings()
    db_manager.set_hidden([first["id"]])

    assert main.main(["--write-report"]) == 0

    output = capsys.readouterr().out
    assert "New listings: 1" in output
    assert "Deleted from the panel (not reported): 1" in output

    [report] = env.glob("rapor-*.txt")
    text = report.read_text(encoding="utf-8")
    assert "Daire 2" in text
    assert "Daire 1" not in text

    data = embedded_data((env / "panel.html").read_text(encoding="utf-8"))
    status = {row["title"]: row["status"] for row in data["rows"]}
    assert status == {
        "Pendik 2+1 Daire 1": "hidden", "Pendik 2+1 Daire 2": "match"
    }
    assert data["api_token"] is None     # the file has no delete buttons


def test_hidden_listing_price_drop_is_not_reported(env, capsys):

    save("1")
    assert main.main(["--write-report"]) == 0     # reported once
    [row] = db_manager.get_all_listings()
    db_manager.set_hidden([row["id"]])

    save("1", price=30000)
    capsys.readouterr()

    assert main.main(["--write-report"]) == 0
    assert "New price drops: 0" in capsys.readouterr().out


# ---------------------------------------------------------------------------
# Panel rows
# ---------------------------------------------------------------------------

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


def test_hidden_rows_keep_their_status_for_undo():

    rows = {
        row["id"]: row for row in panel_rows(
            [listing(1)], PROFILE,
            hidden=[listing(2), listing(3, price=90000)]
        )
    }

    assert rows[1]["status"] == rows[1]["base_status"] == "match"
    assert (rows[2]["status"], rows[2]["base_status"]) == ("hidden", "match")
    assert (rows[3]["status"], rows[3]["base_status"]) == ("hidden", "rejected")


def test_rows_carry_copy_ids_so_copies_are_deleted_too():

    # Same flat posted twice (same title, price, place).
    [row] = panel_rows(
        [listing(1, title="Daire"), listing(2, title="Daire")], PROFILE
    )

    assert row["id"] == 1
    assert row["copy_ids"] == [2]


def test_token_is_embedded_only_when_given():

    page = render_panel([], datetime(2026, 12, 9, 20, 0), api_token="abc")

    assert embedded_data(page)["api_token"] == "abc"


# ---------------------------------------------------------------------------
# Server
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("body", [
    b"[]",
    b'{"ids": [], "hidden": true}',
    b'{"ids": ["1"], "hidden": true}',
    b'{"ids": [true], "hidden": true}',
    b'{"ids": [0], "hidden": true}',
    b'{"ids": [1], "hidden": "yes"}',
    b"not json",
])
def test_bad_requests_are_refused(body):

    with pytest.raises(ValueError):
        panel_server.parse_hide_request(body)


def free_port():
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return probe.getsockname()[1]


@pytest.fixture
def server(env):
    port = free_port()
    token = "test-token"
    httpd = ThreadingHTTPServer(
        ("127.0.0.1", port), panel_server.make_handler(token, port)
    )
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()

    yield port, token

    httpd.shutdown()
    httpd.server_close()


def request(port, method, path, body=None, headers=None, host=None):
    connection = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
    sent = {"Host": host or f"127.0.0.1:{port}"}
    sent.update(headers or {})
    connection.request(method, path, body=body, headers=sent)
    response = connection.getresponse()
    data = response.read().decode("utf-8")
    connection.close()
    return response.status, data


def hide(port, token, listing_ids, hidden=True, **kwargs):
    headers = {"Content-Type": "application/json", "X-Panel-Token": token}
    headers.update(kwargs.pop("headers", {}))
    return request(
        port, "POST", "/api/hidden",
        json.dumps({"ids": listing_ids, "hidden": hidden}),
        headers, **kwargs
    )


def test_server_page_has_token_and_current_data(server):

    port, token = server
    save("1")

    status, page = request(port, "GET", "/")

    assert status == 200
    data = embedded_data(page)
    assert data["api_token"] == token
    assert [row["title"] for row in data["rows"]] == ["Pendik 2+1 Daire 1"]


def test_server_hides_and_restores_listing(server):

    port, token = server
    save("1")
    [row] = db_manager.get_all_listings()

    assert hide(port, token, [row["id"]]) == (200, '{"changed": 1}')
    assert db_manager.get_all_listings() == []

    assert hide(port, token, [row["id"]], hidden=False)[0] == 200
    assert len(db_manager.get_all_listings()) == 1


def test_server_refuses_wrong_token_and_foreign_host(server):

    port, token = server
    save("1")
    [row] = db_manager.get_all_listings()

    assert hide(port, "wrong", [row["id"]])[0] == 403
    assert hide(port, token, [row["id"]], host="evil.example:80")[0] == 403
    assert request(port, "GET", "/", host="evil.example")[0] == 403
    assert hide(
        port, token, [row["id"]], headers={"Content-Type": "text/plain"}
    )[0] == 415

    assert len(db_manager.get_all_listings()) == 1


# ---------------------------------------------------------------------------
# Copies posted after the delete
# ---------------------------------------------------------------------------

def test_copy_posted_later_is_deleted_too(env, capsys):

    save("1", title="Bahçeli 2+1")
    [first] = db_manager.get_all_listings()
    db_manager.set_hidden([first["id"]])

    # Same flat re-posted under a new number; another flat at the same
    # price is a different flat.
    save("2", title="Bahçeli 2+1")
    save("3", title="Başka 2+1")

    assert main.main(["--write-report"]) == 0

    assert "New listings: 1" in capsys.readouterr().out
    assert ids(db_manager.get_all_listings()) == ["3"]
    assert ids(db_manager.get_all_listings(hidden=True)) == ["1", "2"]


def test_copy_at_another_price_is_not_deleted(env):

    save("1", title="Bahçeli 2+1")
    [first] = db_manager.get_all_listings()
    db_manager.set_hidden([first["id"]])
    save("2", title="Bahçeli 2+1", price=31000)

    main.load_listings()

    assert ids(db_manager.get_all_listings()) == ["2"]


def test_undo_restores_copies_so_it_sticks(env):

    save("1", title="Bahçeli 2+1")
    save("2", title="Bahçeli 2+1")
    [first, _] = db_manager.get_all_listings()
    db_manager.set_hidden([first["id"]])
    main.load_listings()                     # copy 2 deleted too

    assert main.restore_with_copies([first["id"]]) == 2

    listings, hidden = main.load_listings()
    assert ids(listings) == ["1", "2"]
    assert hidden == []
