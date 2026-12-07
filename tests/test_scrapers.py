import json
import smtplib

import pytest

import main
import scrape
from database import db_manager
from scrapers import emlakjet, polite_fetcher
from scrapers.emlakjet import (
    is_candidate,
    parse_detail_page,
    parse_search_page,
    search_url
)
from scrapers.polite_fetcher import (
    MIN_DELAY,
    PageNotFound,
    PoliteFetcher,
    ScrapeStopped
)


BASE = "https://www.emlakjet.com"

ROBOTS = "User-Agent: *\nAllow: /\nDisallow: /listings/*\n"

PROFILE = {
    "rooms": "2+1",
    "furnished": True,
    "budget": {"min": 20000, "max": 40000, "currency": "TRY"},
    "locations": ["Kadikoy", "Pendik", "Uskudar"],
    "furnished_required": False,
    "transport": {"maximum_walking_minutes": 15},
    "scoring": {"price": 35, "location": 30, "transport": 20,
                "building": 10, "listing_quality": 5, "furnished": 15}
}


# ---------------------------------------------------------------------------
# Synthetic pages with the same structure as the real site
# ---------------------------------------------------------------------------

def ld_listing(listing_id, price, rooms="2+1",
               location="Kurtköy Mahallesi, Pendik", currency="TRY"):
    url = f"{BASE}/ilan/kiralik-daire-{listing_id}"
    return {
        "@type": "RealEstateListing",
        "name": f"Daire {listing_id}",
        "url": url,
        "offers": {"@type": "Offer", "url": url, "price": price,
                   "priceCurrency": currency},
        "additionalProperty": [
            {"@type": "PropertyValue", "name": "İlan Tipi",
             "value": "Kiralık Daire"},
            {"@type": "PropertyValue", "name": "Konum", "value": location},
            {"@type": "PropertyValue", "name": "Oda Sayısı", "value": rooms}
        ]
    }


def search_page(*listings):
    graph = {"@context": "https://schema.org",
             "@graph": [{"@type": "ItemList",
                         "itemListElement": list(listings)}]}
    return (
        "<html><head>"
        '<script type="application/ld+json">{"@type":"Organization"}</script>'
        f'<script type="application/ld+json">{json.dumps(graph)}</script>'
        "</head><body>...</body></html>"
    )


def detail_page(furnished="Eşyalı", age="5-10"):
    rows = [("İlan Numarası", "1"), ("Oda Sayısı", "2+1")]
    if age is not None:
        rows.append(("Bina Yaşı", f'<span class="i"></span>{age}'))
    if furnished is not None:
        rows.append(("Eşya Durumu", furnished))
    body = "".join(
        f'<div class="row"><dt class="x">{label}</dt>'
        f'<dd class="y">{value}</dd></div>'
        for label, value in rows
    )
    return f"<html><body><dl>{body}</dl></body></html>"


class FakeSite:
    """Transport that serves pages from a dict and records requests."""

    def __init__(self, pages, robots=ROBOTS):
        self.pages = {f"{BASE}/robots.txt": (200, robots), **pages}
        self.requests = []

    def __call__(self, url, user_agent, timeout=20):
        self.requests.append(url)
        return self.pages.get(url, (404, ""))


def fetcher_for(site, sleeps=None):
    return PoliteFetcher(
        BASE,
        delay=0,
        transport=site,
        sleep=(sleeps.append if sleeps is not None else lambda s: None)
    )


# ---------------------------------------------------------------------------
# PoliteFetcher
# ---------------------------------------------------------------------------

def test_fetcher_reads_robots_first_and_waits_before_every_request():

    site = FakeSite({f"{BASE}/a/": (200, "ok")})
    sleeps = []
    fetcher = fetcher_for(site, sleeps)

    assert fetcher.fetch(f"{BASE}/a/") == "ok"
    assert fetcher.fetch(f"{BASE}/a/") == "ok"

    assert site.requests == [f"{BASE}/robots.txt", f"{BASE}/a/", f"{BASE}/a/"]
    assert sleeps == [MIN_DELAY] * 3
    assert fetcher.request_count == 3


def test_fetcher_never_waits_less_than_minimum():

    assert PoliteFetcher(BASE, delay=0.1).delay == MIN_DELAY
    assert PoliteFetcher(BASE, delay=12).delay == 12


def test_disallowed_url_is_never_requested():

    site = FakeSite({})
    fetcher = fetcher_for(site)

    with pytest.raises(ScrapeStopped, match="robots.txt disallows"):
        fetcher.fetch(f"{BASE}/listings/123")

    assert site.requests == [f"{BASE}/robots.txt"]


def test_unreadable_robots_stops_everything():

    site = FakeSite({})
    site.pages[f"{BASE}/robots.txt"] = (403, "")
    fetcher = fetcher_for(site)

    with pytest.raises(ScrapeStopped, match="robots.txt could not be read"):
        fetcher.fetch(f"{BASE}/a/")

    assert site.requests == [f"{BASE}/robots.txt"]


@pytest.mark.parametrize("status", [403, 429, 503])
def test_blocking_status_stops(status):

    fetcher = fetcher_for(FakeSite({f"{BASE}/a/": (status, "")}))

    with pytest.raises(ScrapeStopped, match=rf"refused the request \(HTTP {status}\)"):
        fetcher.fetch(f"{BASE}/a/")


@pytest.mark.parametrize("body", [
    "<div class='g-recaptcha'>",
    "<script src='/cdn-cgi/challenge-platform/x.js'>"
])
def test_challenge_page_stops(body):

    fetcher = fetcher_for(FakeSite({f"{BASE}/a/": (200, body)}))

    with pytest.raises(ScrapeStopped, match="challenge"):
        fetcher.fetch(f"{BASE}/a/")


def test_missing_page_is_skippable():

    fetcher = fetcher_for(FakeSite({}))

    with pytest.raises(PageNotFound):
        fetcher.fetch(f"{BASE}/ilan/gone-1")


def test_fetcher_refuses_other_websites():

    site = FakeSite({})
    fetcher = fetcher_for(site)

    with pytest.raises(ScrapeStopped, match="Refusing"):
        fetcher.fetch("https://www.example.com/")

    assert site.requests == []


def test_network_error_stops():

    def broken(url, user_agent, timeout=20):
        raise TimeoutError("timed out")

    fetcher = PoliteFetcher(BASE, transport=broken, sleep=lambda s: None)

    with pytest.raises(ScrapeStopped, match="TimeoutError"):
        fetcher.fetch(f"{BASE}/a/")


def test_tests_cannot_reach_the_real_network():

    fetcher = PoliteFetcher(BASE, sleep=lambda s: None)

    with pytest.raises(AssertionError, match="must not access the network"):
        fetcher.fetch(f"{BASE}/a/")


# ---------------------------------------------------------------------------
# Parsing
# ---------------------------------------------------------------------------

SORTED = "siralama=dusuk-fiyat"


def test_search_url_uses_ascii_district_slug():

    assert search_url("Üsküdar") == (
        f"{BASE}/kiralik-daire/istanbul-uskudar?filtreler={SORTED}"
    )
    assert search_url("Kadikoy").startswith(
        f"{BASE}/kiralik-daire/istanbul-kadikoy?"
    )


# The format the site itself redirects to (checked on the live site).
@pytest.mark.parametrize("rooms, page, query", [
    ("2+1", 1, f"oda-sayisi=2-1&{SORTED}"),
    ("2 + 1", 1, f"oda-sayisi=2-1&{SORTED}"),
    ("2+1", 3, f"oda-sayisi=2-1&{SORTED}&sayfa=3"),
    (None, 2, f"{SORTED}&sayfa=2"),
    ("stüdyo", 1, SORTED),          # unknown format: no room filter
])
def test_search_url_room_filter_sort_and_page(rooms, page, query):

    assert search_url("Pendik", rooms, page) == (
        f"{BASE}/kiralik-daire/istanbul-pendik?filtreler={query}"
    )


def test_has_next_page():

    assert emlakjet.has_next_page(
        '<link rel="next" href="https://www.emlakjet.com/x?sayfa=2"/>'
    )
    assert not emlakjet.has_next_page('<link rel="prev" href="/x"/>')


def test_has_next_page_from_pagination_links():

    links = (
        '<a href="/kiralik-daire/istanbul-pendik?filtreler=oda-sayisi=2-1'
        '&amp;siralama=dusuk-fiyat&amp;sayfa={}">x</a>'
    )
    html = "".join(links.format(n) for n in (1, 2, 3))

    assert emlakjet.has_next_page(html, page=2)
    assert not emlakjet.has_next_page(html, page=3)


def test_past_price_ceiling():

    # Budget max 40000 + 15% watch margin = 46000.
    below = [{"fiyat": 30000}, {"fiyat": 46000}]
    above = [{"fiyat": 30000}, {"fiyat": 46001}]

    assert not emlakjet.past_price_ceiling(below, PROFILE)
    assert emlakjet.past_price_ceiling(above, PROFILE)
    assert not emlakjet.past_price_ceiling([{"fiyat": None}], PROFILE)


def test_parse_search_page_extracts_listing_fields():

    html = search_page(ld_listing("2001", 33250))

    assert parse_search_page(html) == [{
        "ilan_no": "2001",
        "baslik": "Daire 2001",
        "fiyat": 33250,
        "ilce": "Pendik",
        "mahalle": "Kurtköy",
        "oda_sayisi": "2+1",
        "url": f"{BASE}/ilan/kiralik-daire-2001"
    }]


def test_parse_search_page_skips_duplicates_foreign_currency_and_junk():

    html = search_page(
        ld_listing("2001", 33250),
        ld_listing("2001", 33250),
        ld_listing("2002", 900, currency="USD"),
        {"@type": "RealEstateListing", "url": f"{BASE}/no-id-here"}
    ) + '<script type="application/ld+json">{broken</script>'

    assert [item["ilan_no"] for item in parse_search_page(html)] == ["2001"]


def test_parse_search_page_without_location():

    listing = ld_listing("2001", 33250, location="")
    [item] = parse_search_page(search_page(listing))

    assert item["ilce"] is None
    assert item["mahalle"] is None


def test_parse_search_page_with_no_data():

    assert parse_search_page("<html>nothing</html>") == []


@pytest.mark.parametrize("age, expected", [
    ("31 Ve Üzeri", 31),
    ("5-10", 5),
    ("0 (Yeni)", 0),
    ("Bilinmiyor", None),
    (None, None),
])
def test_parse_detail_page_building_age(age, expected):

    assert parse_detail_page(detail_page(age=age))["bina_yasi"] == expected


def test_parse_detail_page_furnished():

    assert parse_detail_page(detail_page("Eşyalı"))["esyali"] == "Eşyalı"
    assert parse_detail_page(detail_page(None))["esyali"] is None


@pytest.mark.parametrize("changes, expected", [
    ({}, True),
    ({"fiyat": 40000}, True),
    ({"fiyat": 40001}, False),
    ({"fiyat": 19999}, False),
    ({"fiyat": None}, False),
    ({"fiyat": True}, False),
    ({"oda_sayisi": "2 + 1"}, True),
    ({"oda_sayisi": "3+1"}, False),
    ({"ilce": "Üsküdar"}, True),
    ({"ilce": "Beşiktaş"}, False),
    ({"ilce": None}, False),
])
def test_is_candidate(changes, expected):

    listing = {"fiyat": 33000, "oda_sayisi": "2+1", "ilce": "Pendik"}
    listing.update(changes)

    assert is_candidate(listing, PROFILE) is expected


# ---------------------------------------------------------------------------
# scrape()
# ---------------------------------------------------------------------------

def site_with_listings():
    return FakeSite({
        search_url("Kadikoy", "2+1"): (200, search_page(
            ld_listing("1001", 80000, location="Moda Mahallesi, Kadıköy")
        )),
        search_url("Pendik", "2+1"): (200, search_page(
            ld_listing("2001", 33250),
            ld_listing("2002", 30000, rooms="3+1"),
            ld_listing("2003", 38000)
        )),
        search_url("Uskudar", "2+1"): (200, search_page(
            ld_listing("3001", 39000, location="Burhaniye Mahallesi, Üsküdar")
        )),
        f"{BASE}/ilan/kiralik-daire-2001": (200, detail_page("Eşyalı", "5-10")),
        f"{BASE}/ilan/kiralik-daire-2003": (200, detail_page("Eşyasız", "0")),
        f"{BASE}/ilan/kiralik-daire-3001": (200, detail_page("Eşyalı", "31 Ve Üzeri")),
    })


def test_scrape_opens_listing_pages_only_for_candidates():

    site = site_with_listings()

    result = emlakjet.scrape(PROFILE, fetcher_for(site), log=lambda s: None)

    assert result["stopped"] is None
    assert [r["ilan_no"] for r in result["records"]] == ["2001", "2003", "3001"]
    assert result["records"][0]["esyali"] == "Eşyalı"
    assert result["records"][0]["bina_yasi"] == 5

    opened = [u for u in site.requests if "/ilan/" in u]
    assert opened == [
        f"{BASE}/ilan/kiralik-daire-2001",
        f"{BASE}/ilan/kiralik-daire-2003",
        f"{BASE}/ilan/kiralik-daire-3001"
    ]


def test_scrape_respects_detail_limit():

    site = site_with_listings()

    result = emlakjet.scrape(
        PROFILE, fetcher_for(site), max_details=1, log=lambda s: None
    )

    assert len([u for u in site.requests if "/ilan/" in u]) == 1
    # New listings over the limit are left for the next run, never
    # saved without details.
    assert [r["ilan_no"] for r in result["records"]] == ["2001"]
    assert result["deferred"] == 2


def test_scrape_stops_on_block_and_keeps_collected_records():

    site = site_with_listings()
    site.pages[f"{BASE}/ilan/kiralik-daire-2003"] = (429, "")

    result = emlakjet.scrape(PROFILE, fetcher_for(site), log=lambda s: None)

    assert "HTTP 429" in result["stopped"]
    assert [u for u in site.requests if "/ilan/" in u][-1].endswith("2003")
    assert [r["ilan_no"] for r in result["records"]] == ["2001"]
    assert result["records"][0]["esyali"] == "Eşyalı"
    assert result["deferred"] == 2


def test_known_listings_get_price_only_without_page_request():

    site = site_with_listings()

    result = emlakjet.scrape(
        PROFILE, fetcher_for(site), known_ids={"2001", "3001"},
        log=lambda s: None
    )

    assert [u for u in site.requests if "/ilan/" in u] == [
        f"{BASE}/ilan/kiralik-daire-2003"
    ]
    records = {r["ilan_no"]: r for r in result["records"]}
    assert set(records) == {"2001", "2003", "3001"}
    assert records["2001"]["fiyat"] == 33250
    assert "esyali" not in records["2001"]
    assert records["2003"]["esyali"] == "Eşyasız"


def test_follows_next_pages_up_to_limit():

    def page(listing_id):
        return search_page(ld_listing(listing_id, 33000)).replace(
            "</head>", '<link rel="next" href="x"/></head>'
        )

    site = FakeSite({
        search_url("Pendik", "2+1", 1): (200, page("5001")),
        search_url("Pendik", "2+1", 2): (200, page("5002")),
        search_url("Pendik", "2+1", 3): (200, page("5003")),
    })
    profile = dict(PROFILE, locations=["Pendik"])

    result = emlakjet.scrape(
        profile, fetcher_for(site), pages=2, known_ids={"5001", "5002"},
        log=lambda s: None
    )

    assert search_url("Pendik", "2+1", 3) not in site.requests
    assert [r["ilan_no"] for r in result["records"]] == ["5001", "5002"]


def sorted_page(*prices, next_link=True, start=6000):
    page = search_page(*[
        ld_listing(str(start + n), price) for n, price in enumerate(prices)
    ])
    if next_link:
        page = page.replace("</head>", '<link rel="next" href="x"/></head>')
    return page


def test_reads_pages_until_prices_pass_the_watch_range():

    # Cheapest first: page 2 reaches 47000 (> 46000), so page 3 holds
    # nothing within the budget plus watch margin and is not requested.
    site = FakeSite({
        search_url("Pendik", "2+1", 1): (200, sorted_page(
            30000, 38000, start=6000)),
        search_url("Pendik", "2+1", 2): (200, sorted_page(
            41000, 47000, start=6100)),
        search_url("Pendik", "2+1", 3): (200, sorted_page(
            52000, start=6200)),
    })
    profile = dict(PROFILE, locations=["Pendik"])

    result = emlakjet.scrape(
        profile, fetcher_for(site), max_details=0,
        known_ids={"6000", "6001", "6100"}, log=lambda s: None
    )

    assert search_url("Pendik", "2+1", 2) in site.requests
    assert search_url("Pendik", "2+1", 3) not in site.requests
    assert sorted(r["ilan_no"] for r in result["records"]) == [
        "6000", "6001", "6100"
    ]


def test_reads_beyond_three_pages_while_prices_fit():

    pages = {
        search_url("Pendik", "2+1", n): (200, sorted_page(
            20000 + n * 1000, start=7000 + n))
        for n in range(1, 6)
    }
    site = FakeSite(pages)
    profile = dict(PROFILE, locations=["Pendik"])

    emlakjet.scrape(
        profile, fetcher_for(site), max_details=0, log=lambda s: None
    )

    assert search_url("Pendik", "2+1", 5) in site.requests


def test_default_page_limit():

    assert emlakjet.MAX_PAGES >= 5


def test_stops_paging_without_next_link_or_listings():

    site = FakeSite({
        search_url("Pendik", "2+1", 1): (200, search_page(
            ld_listing("5001", 33000)
        )),
    })
    profile = dict(PROFILE, locations=["Pendik"])

    emlakjet.scrape(
        profile, fetcher_for(site), pages=5, known_ids={"5001"},
        log=lambda s: None
    )

    assert search_url("Pendik", "2+1", 2) not in site.requests


def test_scrape_stops_on_blocked_search_page():

    site = site_with_listings()
    site.pages[search_url("Pendik", "2+1")] = (403, "")

    result = emlakjet.scrape(PROFILE, fetcher_for(site), log=lambda s: None)

    assert "HTTP 403" in result["stopped"]
    assert search_url("Uskudar", "2+1") not in site.requests
    assert not any("/ilan/" in u for u in site.requests)


def test_scrape_skips_removed_listing():

    site = site_with_listings()
    del site.pages[f"{BASE}/ilan/kiralik-daire-2003"]

    result = emlakjet.scrape(PROFILE, fetcher_for(site), log=lambda s: None)

    assert result["stopped"] is None
    assert [r["ilan_no"] for r in result["records"]] == ["2001", "3001"]


# ---------------------------------------------------------------------------
# scrape.py -> inbox -> main.py
# ---------------------------------------------------------------------------

@pytest.fixture
def scrape_env(tmp_path, monkeypatch):

    monkeypatch.setattr(db_manager, "DB_PATH", tmp_path / "scrape_test.db")
    monkeypatch.setattr(main, "IMPORTS_DIR", tmp_path / "imports")
    monkeypatch.setattr(main, "DATA_SOURCES", [])
    monkeypatch.setattr(main, "load_search_profile", lambda: dict(PROFILE))

    def forbidden(*args, **kwargs):
        raise AssertionError("Email sending must not happen in dry run.")

    monkeypatch.setattr(main, "send_email", forbidden)
    monkeypatch.setattr(smtplib, "SMTP", forbidden)

    return tmp_path / "imports"


def test_scraped_listings_are_imported_by_main(scrape_env, capsys):

    exit_code = scrape.run(
        ["emlakjet"], fetcher=fetcher_for(site_with_listings())
    )

    assert exit_code == 0
    [written] = list((scrape_env / "emlakjet").glob("*.json"))
    assert not list((scrape_env / "emlakjet").glob("*.part"))

    assert main.main() == 0

    assert not written.exists()

    connection = db_manager.get_connection()
    try:
        rows = [tuple(r) for r in connection.execute(
            "SELECT source, source_listing_id, price, district, "
            "neighborhood, furnished, building_age "
            "FROM listings ORDER BY source_listing_id"
        ).fetchall()]
    finally:
        connection.close()

    assert rows == [
        ("emlakjet", "2001", 33250, "Pendik", "Kurtköy", 1, 5),
        ("emlakjet", "2003", 38000, "Pendik", "Kurtköy", 0, 0),
        ("emlakjet", "3001", 39000, "Üsküdar", "Burhaniye", 1, 31),
    ]


def test_scrape_reports_stop_with_exit_code_1(scrape_env, capsys):

    site = site_with_listings()
    site.pages[search_url("Kadikoy", "2+1")] = (429, "")

    exit_code = scrape.run(["emlakjet"], fetcher=fetcher_for(site))

    output = capsys.readouterr().out

    assert exit_code == 1
    assert "STOPPED" in output
    assert not (scrape_env / "emlakjet").exists()


def test_scrape_cli_rejects_unknown_site():

    with pytest.raises(SystemExit):
        scrape.parse_args(["sahibinden"])


def test_polite_fetcher_module_is_guarded():

    with pytest.raises(AssertionError):
        polite_fetcher.urllib_transport(f"{BASE}/", "ua")


def test_watched_listings_are_saved_but_opened_last():

    site = FakeSite({
        search_url("Kadikoy", "2+1"): (200, search_page()),
        search_url("Pendik", "2+1"): (200, search_page(
            ld_listing("4001", 44000),          # watched: above budget
            ld_listing("4002", 46001),          # too far above: ignored
            ld_listing("2001", 33250)           # in budget
        )),
        search_url("Uskudar", "2+1"): (200, search_page()),
        f"{BASE}/ilan/kiralik-daire-2001": (200, detail_page("Eşyalı", "5")),
        f"{BASE}/ilan/kiralik-daire-4001": (200, detail_page("Eşyalı", "5")),
    })

    result = emlakjet.scrape(
        PROFILE, fetcher_for(site), max_details=1, log=lambda s: None
    )

    # In-budget listing first; the watched one waits for the next run.
    assert [r["ilan_no"] for r in result["records"]] == ["2001"]
    assert [u for u in site.requests if "/ilan/" in u] == [
        f"{BASE}/ilan/kiralik-daire-2001"
    ]
    assert result["deferred"] == 1

    result = emlakjet.scrape(
        PROFILE, fetcher_for(site), max_details=2, log=lambda s: None
    )

    assert [r["ilan_no"] for r in result["records"]] == ["2001", "4001"]


def test_second_scrape_skips_known_listing_pages_and_keeps_details(
    scrape_env
):

    assert scrape.run(["emlakjet"], fetcher=fetcher_for(site_with_listings())) == 0
    assert main.main() == 0

    # Next day: 2001 got cheaper, nothing else changed.
    site = site_with_listings()
    site.pages[search_url("Pendik", "2+1")] = (200, search_page(
        ld_listing("2001", 32000),
        ld_listing("2003", 38000)
    ))

    assert scrape.run(["emlakjet"], fetcher=fetcher_for(site)) == 0
    assert not any("/ilan/" in u for u in site.requests)

    assert main.main() == 0

    connection = db_manager.get_connection()
    try:
        row = connection.execute(
            "SELECT price, furnished, building_age FROM listings "
            "WHERE source_listing_id = '2001'"
        ).fetchone()
    finally:
        connection.close()

    # Price updated, details from the first visit kept.
    assert tuple(row) == (32000, 1, 5)


def test_known_listing_price_is_tracked_even_outside_watch_range():
    """
    A stored listing whose price rose above the watch range still gets
    its new price recorded, so price history stays complete.
    """

    site = site_with_listings()
    site.pages[search_url("Pendik", "2+1")] = (200, search_page(
        ld_listing("2001", 52000)
    ))

    result = emlakjet.scrape(
        PROFILE, fetcher_for(site), known_ids={"2001"}, log=lambda s: None
    )

    assert {r["ilan_no"]: r["fiyat"] for r in result["records"]}.get(
        "2001"
    ) == 52000
