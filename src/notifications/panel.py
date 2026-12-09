"""
Listing panel: one self-contained HTML page with every listing still on
the site, in three tabs (suitable / to check / rejected with reasons),
with filters, sorting, price history and links.

Written to data/reports/panel.html by every daily run (and by
`python src/build_panel.py`). The page loads nothing from the internet;
the data is embedded in it.

Served by `python src/panel_server.py` the page also gets a "Sil"
button per listing: deleted listings move to a "Silinen" tab (with an
undo button) and are never reported again.
"""

import json
import os
from datetime import datetime
from pathlib import Path

from analysis.duplicates import collapse_duplicates
from analysis.filter_engine import evaluate_listing
from analysis.market import market_index
from analysis.opportunity import destinations, opportunity, opportunity_settings
from analysis.scoring_engine import score_listing
from database import db_manager
from notifications.notification_manager import initialize_notification_table


PANEL_FILE_NAME = "panel.html"

STATUSES = {"MATCH": "match", "REVIEW": "check", "REJECTED": "rejected"}

REASONS_TR = {
    "Price information missing": "Fiyat bilgisi yok",
    "Price outside budget": "Fiyat bütçe dışında",
    "Price outside budget for an unfurnished listing":
        "Eşyasız için fiyat yüksek",
    "District information missing": "İlçe bilgisi yok",
    "District not preferred": "İlçe aranan ilçelerden değil",
    "Room information missing": "Oda bilgisi yok",
    "Room type does not match": "Oda sayısı aranan değil",
    "Furnished information missing": "Eşya durumu bilinmiyor",
    "Furnished preference does not match": "Eşya durumu uymuyor",
    "Metro distance information missing": "Metro mesafesi bilinmiyor",
    "Metro distance exceeds limit": "Metroya uzak",
}


def safe_url(url):
    """Only http(s) links are shown as links."""

    if isinstance(url, str) and url.lower().startswith(
        ("http://", "https://")
    ):
        return url

    return ""


def load_history_and_notifications():
    """
    ({listing_id: [[recorded_at, price], ...]}, {listing_id: notified_at})
    """

    initialize_notification_table()

    connection = db_manager.get_connection()

    try:
        history = {}

        for row in connection.execute(
            "SELECT listing_id, price, recorded_at FROM price_history "
            "ORDER BY id"
        ):
            history.setdefault(row["listing_id"], []).append(
                [row["recorded_at"], row["price"]]
            )

        notified = {
            row["listing_id"]: row["notified_at"]
            for row in connection.execute(
                "SELECT listing_id, notified_at FROM notification_log"
            )
        }

        return history, notified

    finally:
        connection.close()


def _row(item, status, history, notified):
    listing = item["listing"]
    prices = history.get(listing["id"], [])
    furnished = listing.get("furnished")

    return {
        "id": listing["id"],
        "source": listing.get("source"),
        "title": str(listing.get("title") or ""),
        "url": safe_url(listing.get("listing_url")),
        "price": listing.get("price"),
        "previous_price": prices[-2][1] if len(prices) >= 2 else None,
        "district": listing.get("district"),
        "neighborhood": listing.get("neighborhood"),
        "rooms": listing.get("room_type"),
        "furnished": None if furnished is None else bool(furnished),
        "building_age": listing.get("building_age"),
        "metro": listing.get("metro_walking_minutes"),
        "station": listing.get("nearest_station"),
        "status": status,
        # Status before deletion: where "Geri al" puts the listing back.
        "base_status": item.get("base_status", status),
        "reasons": [REASONS_TR.get(r, r) for r in item["reasons"]],
        "score": item["scoring"]["score"],
        "coverage": item["scoring"]["coverage"],
        "added": listing.get("created_at"),
        "last_seen": listing.get("last_seen_at"),
        "notified": notified.get(listing["id"]),
        "history": prices,
        "copies": [
            safe_url(copy.get("listing_url"))
            for copy in item.get("duplicates", [])
        ],
        "copy_ids": [
            copy["id"] for copy in item.get("duplicates", [])
            if copy.get("id") is not None
        ],
        # Opportunity: trips to the user's places, price against
        # comparable listings, and the combined score.
        "opportunity": item["opportunity"]["score"],
        "opportunity_coverage": item["opportunity"]["coverage"],
        "trips": item["opportunity"]["trips"],
        "market": item["opportunity"]["market"],
        "market_diff": (item["opportunity"]["market"] or {}).get("diff_pct"),
    }


def panel_rows(listings, profile, history=None, notified=None, hidden=()):
    """
    One row per flat: every listing evaluated and scored; re-posted
    copies are shown once (as in the report), best score first.
    Listings deleted from the panel (`hidden`) get the status "hidden".
    """

    history = history or {}
    notified = notified or {}

    # Comparables: every listing still on the site, deleted ones too
    # (they are still part of the market).
    index = market_index(list(listings) + list(hidden))

    groups = {status: [] for status in STATUSES.values()}
    groups["hidden"] = []

    for listing, is_hidden in (
        [(item, False) for item in listings]
        + [(item, True) for item in hidden]
    ):
        evaluation = evaluate_listing(listing, profile)
        status = "hidden" if is_hidden else STATUSES[evaluation["status"]]

        scoring = score_listing(listing, profile)

        groups[status].append({
            "base_status": STATUSES[evaluation["status"]],
            "listing": listing,
            "reasons": evaluation["reasons"],
            "scoring": scoring,
            "opportunity": opportunity(
                listing, scoring["score"], profile, index
            ),
        })

    rows = []

    for status, items in groups.items():
        items.sort(key=lambda item: item["scoring"]["score"], reverse=True)

        rows += [
            _row(item, status, history, notified)
            for item in collapse_duplicates(items)
        ]

    return rows


def _embed_json(data):
    """JSON that cannot end the <script> element it is placed in."""

    return (
        json.dumps(data, ensure_ascii=False)
        .replace("&", "\\u0026")
        .replace("<", "\\u003c")
        .replace(">", "\\u003e")
        .replace(" ", "\\u2028")
        .replace(" ", "\\u2029")
    )


def panel_places(profile):
    """The user's destinations and the opportunity badge threshold."""

    profile = profile or {}

    return {
        "places": [
            {
                "key": place["key"],
                "name": place.get("name") or place["key"],
                "label": place.get("label") or place.get("name") or place["key"],
            }
            for place in destinations(profile)
        ],
        "badge_score": opportunity_settings(profile)["badge_score"],
    }


def render_panel(rows, generated_at, api_token=None, profile=None):
    """
    The panel page. With api_token (only when panel_server serves it)
    the page can delete listings through the server.
    """

    payload = {
        "generated": generated_at.strftime("%Y-%m-%d %H:%M"),
        "generated_iso": generated_at.astimezone().isoformat(),
        "rows": rows,
        "api_token": api_token,
    }
    payload.update(panel_places(profile))

    return PANEL_TEMPLATE.replace("__DATA__", _embed_json(payload))


def build_rows(listings, profile, hidden=()):
    """Panel rows with price history and notification dates."""

    history, notified = load_history_and_notifications()

    return panel_rows(listings, profile, history, notified, hidden)


def write_panel(listings, profile, reports_dir, hidden=(), now=None):
    """Write the panel page (atomically) and return its path."""

    rows = build_rows(listings, profile, hidden)

    reports_dir = Path(reports_dir)
    reports_dir.mkdir(parents=True, exist_ok=True)

    path = reports_dir / PANEL_FILE_NAME
    partial = path.with_suffix(".html.part")

    partial.write_text(
        render_panel(rows, now or datetime.now(), profile=profile),
        encoding="utf-8"
    )
    os.replace(partial, path)

    return path


PANEL_TEMPLATE = r"""<!DOCTYPE html>
<html lang="tr">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Kiralık ilan paneli</title>
<style>
  :root {
    --bg: #f6f7f9; --panel: #ffffff; --text: #1c2024; --muted: #5f6b76;
    --border: #dde2e7; --accent: #2457c5; --accent-soft: #e7eefc;
    --good: #1d7a46; --good-soft: #e3f4ea; --warn: #9a6200;
    --warn-soft: #fdf1dc; --bad: #b3261e; --bad-soft: #fbe7e6;
  }
  @media (prefers-color-scheme: dark) {
    :root {
      --bg: #121417; --panel: #1b1e22; --text: #e6e8eb; --muted: #9aa4ae;
      --border: #2e333a; --accent: #7ea3f2; --accent-soft: #1e2a44;
      --good: #6fcf97; --good-soft: #17301f; --warn: #f2c26b;
      --warn-soft: #3a2d14; --bad: #f28b82; --bad-soft: #3b1a18;
    }
  }
  * { box-sizing: border-box; }
  body {
    margin: 0; background: var(--bg); color: var(--text);
    font: 15px/1.45 system-ui, -apple-system, "Segoe UI", Roboto, sans-serif;
  }
  header, main { max-width: 1280px; margin: 0 auto; padding: 0 20px; }
  header { padding-top: 24px; }
  h1 { font-size: 22px; margin: 0 0 4px; }
  .sub { color: var(--muted); margin: 0 0 18px; }
  .tabs { display: flex; gap: 6px; flex-wrap: wrap; margin-bottom: 14px; }
  .tab {
    border: 1px solid var(--border); background: var(--panel);
    color: var(--text); border-radius: 999px; padding: 7px 14px;
    font: inherit; cursor: pointer;
  }
  .tab[aria-selected="true"] {
    background: var(--accent); border-color: var(--accent); color: #fff;
  }
  .tab .count { opacity: .8; margin-left: 4px; }
  .filters {
    display: flex; gap: 10px 14px; flex-wrap: wrap; align-items: end;
    background: var(--panel); border: 1px solid var(--border);
    border-radius: 10px; padding: 12px 14px; margin-bottom: 14px;
  }
  .filters label { display: flex; flex-direction: column; gap: 3px;
    font-size: 13px; color: var(--muted); }
  .filters label.check { flex-direction: row; align-items: center;
    gap: 6px; color: var(--text); padding-bottom: 6px; }
  .filters input[type=search], .filters input[type=number], .filters select {
    font: inherit; color: var(--text); background: var(--bg);
    border: 1px solid var(--border); border-radius: 6px; padding: 6px 8px;
  }
  .filters input[type=number] { width: 110px; }
  .filters input[type=search] { width: 220px; }
  .reset { font: inherit; background: none; border: 0; color: var(--accent);
    cursor: pointer; padding: 6px 0; }
  .shown { color: var(--muted); font-size: 13px; margin: 0 0 8px; }
  .table-wrap { overflow-x: auto; background: var(--panel);
    border: 1px solid var(--border); border-radius: 10px; }
  table { border-collapse: collapse; width: 100%; min-width: 980px; }
  th, td { text-align: left; padding: 10px 12px; vertical-align: top;
    border-bottom: 1px solid var(--border); }
  th { font-size: 13px; color: var(--muted); font-weight: 600;
    white-space: nowrap; position: sticky; top: 0; background: var(--panel); }
  th button { font: inherit; color: inherit; background: none; border: 0;
    padding: 0; cursor: pointer; }
  th button[aria-sort="ascending"]::after { content: " ▲"; }
  th button[aria-sort="descending"]::after { content: " ▼"; }
  td.num, th.num { text-align: right; white-space: nowrap; }
  tr.main-row:hover td { background: var(--accent-soft); }
  .title a { color: var(--accent); font-weight: 600; text-decoration: none; }
  .title a:hover { text-decoration: underline; }
  .meta { color: var(--muted); font-size: 13px; }
  .badge { display: inline-block; font-size: 12px; border-radius: 999px;
    padding: 1px 8px; margin: 3px 4px 0 0; white-space: nowrap; }
  .b-new { background: var(--accent-soft); color: var(--accent); }
  .b-drop { background: var(--good-soft); color: var(--good); }
  .b-ok { background: var(--good-soft); color: var(--good); font-weight: 600; }
  .b-reason { background: var(--bad-soft); color: var(--bad); }
  .b-check { background: var(--warn-soft); color: var(--warn); }
  .b-hidden { background: var(--border); color: var(--muted); }
  .b-best { background: var(--good); color: #fff; font-weight: 600; }
  .cheap { color: var(--good); font-size: 13px; white-space: nowrap; }
  .dear { color: var(--muted); font-size: 13px; white-space: nowrap; }
  .trip { white-space: nowrap; }
  .trip b { font-weight: 600; }
  th .sorts { display: flex; gap: 8px; }
  .opp { font-weight: 700; }
  .del { font: inherit; font-size: 13px; background: none;
    border: 1px solid var(--border); border-radius: 6px; color: var(--bad);
    cursor: pointer; padding: 3px 9px; white-space: nowrap; }
  .del:hover { background: var(--bad-soft); border-color: var(--bad); }
  .del.undo { color: var(--accent); }
  .del.undo:hover { background: var(--accent-soft); border-color: var(--accent); }
  .del:disabled { opacity: .5; cursor: wait; }
  .notice { margin: 0 0 12px; padding: 9px 12px; border-radius: 8px;
    background: var(--warn-soft); color: var(--warn); font-size: 14px; }
  .notice[hidden] { display: none; }
  .was { color: var(--muted); text-decoration: line-through; font-size: 13px; }
  .more { font: inherit; font-size: 13px; background: none; border: 0;
    color: var(--accent); cursor: pointer; padding: 0; }
  tr.detail-row td { background: var(--bg); }
  .detail { display: grid; gap: 6px 28px;
    grid-template-columns: repeat(auto-fit, minmax(240px, 1fr)); }
  .detail h3 { font-size: 13px; color: var(--muted); margin: 0 0 4px; }
  .detail ul { margin: 0; padding-left: 18px; }
  .empty { padding: 28px; text-align: center; color: var(--muted); }
  footer { max-width: 1280px; margin: 18px auto 30px; padding: 0 20px;
    color: var(--muted); font-size: 13px; }
</style>
</head>
<body>
<header>
  <h1>Kiralık ilan paneli</h1>
  <p class="sub" id="sub"></p>
  <div class="tabs" role="tablist" id="tabs"></div>
</header>
<main>
  <form class="filters" id="filters" onsubmit="return false">
    <label>Ara
      <input type="search" id="q" placeholder="Başlık, mahalle, istasyon">
    </label>
    <label>İlçe <select id="district"><option value="">Tümü</option></select></label>
    <label>Oda <select id="rooms"><option value="">Tümü</option></select></label>
    <label>En fazla fiyat (TL) <input type="number" id="maxPrice" min="0" step="1000"></label>
    <span id="placeFilters" style="display:contents"></span>
    <label>Metroya en fazla (dk) <input type="number" id="maxMetro" min="0" step="1"></label>
    <label class="check"><input type="checkbox" id="onlyNew"> Son 24 saatte eklenen</label>
    <label class="check"><input type="checkbox" id="onlyDrop"> Fiyatı düşen</label>
    <label class="check"><input type="checkbox" id="onlyFurnished"> Yalnız eşyalı</label>
    <label class="check"><input type="checkbox" id="onlyCheap"> Emsalinden ucuz</label>
    <button type="button" class="reset" id="reset">Filtreleri temizle</button>
  </form>
  <p class="notice" id="notice" role="status" hidden></p>
  <p class="shown" id="shown" aria-live="polite"></p>
  <div class="table-wrap">
    <table>
      <thead><tr>
        <th>İlan</th>
        <th>Konum</th>
        <th>Oda · Eşya · Bina</th>
        <th><span class="sorts" id="tripHead"><button type="button" data-sort="metro">Metro</button></span></th>
        <th class="num"><button type="button" data-sort="price">Fiyat</button>
          <div><button type="button" data-sort="market_diff" class="meta">Emsal farkı</button></div></th>
        <th class="num"><button type="button" data-sort="opportunity" title="Ulaşım, emsal fiyatı ve puanın birleşimi">Fırsat</button></th>
        <th class="num"><button type="button" data-sort="score">Puan</button></th>
        <th><button type="button" data-sort="added">Eklendi</button></th>
        <th id="actionHead"><span class="meta">Sil</span></th>
      </tr></thead>
      <tbody id="rows"></tbody>
    </table>
  </div>
</main>
<footer id="foot"></footer>
<script id="panel-data" type="application/json">__DATA__</script>
<script>
(function () {
  "use strict";
  var DATA = JSON.parse(document.getElementById("panel-data").textContent);
  var ROWS = DATA.rows;
  var GENERATED = new Date(DATA.generated_iso);
  var TOKEN = DATA.api_token;
  var PLACES = DATA.places || [];
  var BADGE = DATA.badge_score;
  var COLS = TOKEN ? 9 : 8;
  var TABS = [
    ["best", "Fırsatlar"], ["match", "Uygun"], ["check", "Kontrol et"],
    ["rejected", "Elenen"], ["all", "Tümü"]
  ];
  // Trip minutes as plain fields, for sorting and filtering.
  ROWS.forEach(function (r) {
    PLACES.forEach(function (p) {
      var trip = r.trips && r.trips[p.key];
      r["trip_" + p.key] = trip ? trip.minutes : null;
    });
  });
  if (TOKEN || ROWS.some(function (r) { return r.status === "hidden"; })) {
    TABS.push(["hidden", "Silinen"]);
  }
  var STATUS_TEXT = { match: "Uygun", check: "Kontrol et", rejected: "Elenen",
                      hidden: "Silinen" };
  var state = { tab: "best", sort: "opportunity", dir: -1, open: {} };
  function inTab(r, tab) {
    if (tab === "all") return r.status !== "hidden";
    if (tab === "best") return r.status === "match" || r.status === "check";
    return r.status === tab;
  }

  function $(id) { return document.getElementById(id); }
  function el(tag, cls, text) {
    var node = document.createElement(tag);
    if (cls) node.className = cls;
    if (text !== undefined && text !== null) node.textContent = text;
    return node;
  }
  function parseUtc(value) {
    // Database times are UTC: "2026-12-07 17:11:54".
    return value ? new Date(String(value).replace(" ", "T") + "Z") : null;
  }
  function money(n) {
    return n === null || n === undefined ? "?" :
      n.toLocaleString("tr-TR") + " TL";
  }
  function dateText(value) {
    var d = parseUtc(value);
    return d ? d.toLocaleDateString("tr-TR", { day: "numeric", month: "short" }) +
      " " + d.toLocaleTimeString("tr-TR", { hour: "2-digit", minute: "2-digit" }) : "?";
  }
  function isNew(row) {
    var d = parseUtc(row.added);
    return d && (GENERATED - d) <= 24 * 3600 * 1000;
  }
  function dropped(row) {
    return row.previous_price !== null && row.price < row.previous_price;
  }
  function diffText(diff) {
    if (diff === null || diff === undefined) return "";
    if (Math.abs(diff) < 3) return "Emsaliyle aynı fiyatta";
    return "Emsalinden %" + Math.round(Math.abs(diff)) + (diff < 0 ? " ucuz" : " pahalı");
  }
  function norm(s) {
    return String(s || "").toLocaleLowerCase("tr-TR")
      .normalize("NFKD").replace(/[̀-ͯ]/g, "").replace(/ı/g, "i");
  }

  // Filter options from the data.
  function fillSelect(id, values) {
    var select = $(id);
    values.filter(function (v, i, a) { return v && a.indexOf(v) === i; })
      .sort(function (a, b) { return a.localeCompare(b, "tr"); })
      .forEach(function (v) { select.appendChild(el("option", null, v)).value = v; });
  }
  PLACES.forEach(function (p) {
    var label = el("label", null, p.name + "'e en fazla (dk) ");
    label.title = p.label;
    var input = el("input");
    input.type = "number"; input.min = "0"; input.step = "5";
    input.id = "max_" + p.key;
    label.appendChild(input);
    $("placeFilters").appendChild(label);
    var b = el("button", null, p.name);
    b.type = "button"; b.dataset.sort = "trip_" + p.key;
    b.title = p.label + " (tahmini toplu taşıma süresi)";
    $("tripHead").insertBefore(b, $("tripHead").lastChild);
  });
  fillSelect("district", ROWS.map(function (r) { return r.district; }));
  fillSelect("rooms", ROWS.map(function (r) { return r.rooms; }));

  function filtered(ignoreTab) {
    var q = norm($("q").value.trim());
    var district = $("district").value, rooms = $("rooms").value;
    var maxPrice = parseFloat($("maxPrice").value);
    var maxMetro = parseFloat($("maxMetro").value);
    return ROWS.filter(function (r) {
      if (!ignoreTab && !inTab(r, state.tab)) return false;
      for (var i = 0; i < PLACES.length; i++) {
        var limit = parseFloat($("max_" + PLACES[i].key).value);
        var minutes = r["trip_" + PLACES[i].key];
        if (!isNaN(limit) && (minutes === null || minutes > limit)) return false;
      }
      if ($("onlyCheap").checked && !(r.market_diff !== null && r.market_diff < 0)) return false;
      if (district && r.district !== district) return false;
      if (rooms && r.rooms !== rooms) return false;
      if (!isNaN(maxPrice) && r.price > maxPrice) return false;
      if (!isNaN(maxMetro) && (r.metro === null || r.metro > maxMetro)) return false;
      if ($("onlyNew").checked && !isNew(r)) return false;
      if ($("onlyDrop").checked && !dropped(r)) return false;
      if ($("onlyFurnished").checked && r.furnished !== true) return false;
      if (q && norm([r.title, r.district, r.neighborhood, r.station,
                     r.reasons.join(" ")].join(" ")).indexOf(q) < 0) return false;
      return true;
    });
  }

  function sortRows(rows) {
    var key = state.sort, dir = state.dir;
    return rows.slice().sort(function (a, b) {
      var x = a[key], y = b[key];
      // Missing values always last.
      if (x === null || x === undefined) return (y === null || y === undefined) ? 0 : 1;
      if (y === null || y === undefined) return -1;
      if (key === "added") { x = parseUtc(x); y = parseUtc(y); }
      return x < y ? -dir : x > y ? dir : 0;
    });
  }

  function renderTabs() {
    var base = filtered(true);
    var tabs = $("tabs");
    tabs.textContent = "";
    TABS.forEach(function (t) {
      var count = base.filter(function (r) { return inTab(r, t[0]); }).length;
      var b = el("button", "tab", t[1]);
      b.type = "button";
      b.setAttribute("role", "tab");
      b.setAttribute("aria-selected", String(state.tab === t[0]));
      b.appendChild(el("span", "count", "(" + count + ")"));
      b.addEventListener("click", function () { state.tab = t[0]; render(); });
      tabs.appendChild(b);
    });
  }

  function detailRow(r) {
    var tr = el("tr", "detail-row");
    var td = el("td"); td.colSpan = COLS;
    var grid = el("div", "detail");

    var why = el("div");
    why.appendChild(el("h3", null, "Durum"));
    var whyList = el("ul");
    whyList.appendChild(el("li", null, STATUS_TEXT[r.status]));
    r.reasons.forEach(function (x) { whyList.appendChild(el("li", null, x)); });
    why.appendChild(whyList);
    grid.appendChild(why);

    if (PLACES.length) {
      var trips = el("div");
      trips.appendChild(el("h3", null, "Ulaşım (tahmini)"));
      var tripList = el("ul");
      PLACES.forEach(function (p) {
        var trip = r.trips && r.trips[p.key];
        tripList.appendChild(el("li", null, p.label + ": " +
          (trip ? trip.minutes + " dk, " + trip.route : "konum bilinmiyor")));
      });
      trips.appendChild(tripList);
      grid.appendChild(trips);
    }

    var market = el("div");
    market.appendChild(el("h3", null, "Emsal fiyat"));
    var marketList = el("ul");
    if (r.market) {
      marketList.appendChild(el("li", null, r.market.group + ": medyan " +
        money(r.market.median) + " (" + r.market.count + " ilan)"));
      marketList.appendChild(el("li", null, diffText(r.market_diff)));
    } else {
      marketList.appendChild(el("li", null, "Karşılaştıracak yeterli ilan yok"));
    }
    marketList.appendChild(el("li", "meta",
      "Emsaller bütçe civarındaki ilanlar; pahalı ilanlar taranmadığı için medyan piyasanın biraz altındadır."));
    market.appendChild(marketList);
    grid.appendChild(market);

    var hist = el("div");
    hist.appendChild(el("h3", null, "Fiyat geçmişi"));
    var histList = el("ul");
    r.history.forEach(function (h) {
      histList.appendChild(el("li", null, dateText(h[0]) + ": " + money(h[1])));
    });
    if (!r.history.length) histList.appendChild(el("li", null, "Kayıt yok"));
    hist.appendChild(histList);
    grid.appendChild(hist);

    var info = el("div");
    info.appendChild(el("h3", null, "Kayıt"));
    var infoList = el("ul");
    infoList.appendChild(el("li", null, "İlk görülme: " + dateText(r.added)));
    infoList.appendChild(el("li", null, "Son görülme: " + dateText(r.last_seen)));
    infoList.appendChild(el("li", null, r.notified ?
      "Raporda bildirildi: " + dateText(r.notified) : "Henüz bildirilmedi"));
    infoList.appendChild(el("li", null, "Puan: " + r.score + "/100 (veri %" + r.coverage + ")"));
    if (r.opportunity !== null) infoList.appendChild(el("li", null,
      "Fırsat puanı: " + r.opportunity + "/100 (veri %" + r.opportunity_coverage + ")"));
    infoList.appendChild(el("li", null, "Kaynak: " + r.source + " #" + r.id));
    info.appendChild(infoList);
    grid.appendChild(info);

    if (r.copies.length) {
      var copies = el("div");
      copies.appendChild(el("h3", null, "Aynı ilan başka numarayla"));
      var copyList = el("ul");
      r.copies.forEach(function (url) {
        var li = el("li");
        if (url) {
          var a = el("a", null, url); a.href = url;
          a.target = "_blank"; a.rel = "noopener noreferrer";
          li.appendChild(a);
        } else { li.textContent = "(bağlantı yok)"; }
        copyList.appendChild(li);
      });
      copies.appendChild(copyList);
      grid.appendChild(copies);
    }

    td.appendChild(grid);
    tr.appendChild(td);
    return tr;
  }

  function mainRow(r) {
    var tr = el("tr", "main-row");

    var title = el("td", "title");
    if (r.url) {
      var a = el("a", null, r.title || "(başlıksız)");
      a.href = r.url; a.target = "_blank"; a.rel = "noopener noreferrer";
      title.appendChild(a);
    } else { title.appendChild(el("span", null, r.title)); }
    var badges = el("div");
    if (state.tab === "all" || state.tab === "best") badges.appendChild(el("span",
      r.status === "match" ? "badge b-ok" : r.status === "check" ? "badge b-check" :
      r.status === "hidden" ? "badge b-hidden" : "badge b-reason",
      STATUS_TEXT[r.status]));
    if (r.status !== "hidden" && r.status !== "rejected" && r.opportunity !== null &&
        BADGE !== null && r.opportunity >= BADGE) {
      badges.appendChild(el("span", "badge b-best", "Fırsat"));
    }
    if (isNew(r)) badges.appendChild(el("span", "badge b-new", "Yeni"));
    if (dropped(r)) badges.appendChild(el("span", "badge b-drop", "Fiyat düştü"));
    if (r.status !== "match" && r.status !== "hidden") r.reasons.forEach(function (x) {
      badges.appendChild(el("span", r.status === "check" ? "badge b-check" : "badge b-reason", x));
    });
    if (r.copies.length) badges.appendChild(el("span", "meta", "+" + r.copies.length + " kopya "));
    var more = el("button", "more", state.open[r.id] ? "Gizle" : "Ayrıntı");
    more.type = "button";
    more.setAttribute("aria-expanded", String(!!state.open[r.id]));
    more.addEventListener("click", function () {
      state.open[r.id] = !state.open[r.id]; renderRows();
    });
    badges.appendChild(more);
    title.appendChild(badges);
    tr.appendChild(title);

    var place = el("td");
    place.appendChild(el("div", null, r.district || "?"));
    place.appendChild(el("div", "meta", r.neighborhood || ""));
    tr.appendChild(place);

    var home = el("td");
    home.appendChild(el("div", null, r.rooms || "?"));
    home.appendChild(el("div", "meta",
      (r.furnished === true ? "Eşyalı" : r.furnished === false ? "Eşyasız" : "Eşya ?") +
      " · " + (r.building_age === null ? "bina yaşı ?" : r.building_age + " yaş")));
    tr.appendChild(home);

    var metro = el("td");
    PLACES.forEach(function (p) {
      var minutes = r["trip_" + p.key];
      var line = el("div", "trip");
      line.appendChild(el("span", null, p.name + " "));
      line.appendChild(el("b", null, minutes === null ? "?" : minutes + " dk"));
      metro.appendChild(line);
    });
    metro.appendChild(el("div", "meta", "Metro: " +
      (r.metro === null ? "bilinmiyor" : r.metro + " dk yürüme")));
    tr.appendChild(metro);

    var price = el("td", "num");
    price.appendChild(el("div", null, money(r.price)));
    if (dropped(r)) price.appendChild(el("div", "was", money(r.previous_price)));
    if (r.market_diff !== null && Math.abs(r.market_diff) >= 3) {
      price.appendChild(el("div", r.market_diff < 0 ? "cheap" : "dear", diffText(r.market_diff)));
    }
    tr.appendChild(price);

    tr.appendChild(el("td", "num opp", r.opportunity === null ? "?" : String(Math.round(r.opportunity))));
    tr.appendChild(el("td", "num", String(r.score)));
    tr.appendChild(el("td", "meta", dateText(r.added)));

    if (TOKEN) {
      var action = el("td");
      var undo = r.status === "hidden";
      var del = el("button", undo ? "del undo" : "del", undo ? "Geri al" : "Sil");
      del.type = "button";
      del.title = undo ? "İlanı panele ve raporlara geri getir" :
        "Bu ilanı bir daha gösterme ve raporlama";
      del.setAttribute("aria-label", (undo ? "Geri al: " : "Sil: ") + (r.title || "ilan"));
      del.addEventListener("click", function () { setHidden(r, !undo, del); });
      action.appendChild(del);
      tr.appendChild(action);
    }
    return tr;
  }

  function showNotice(text) {
    var n = $("notice");
    n.textContent = text || "";
    n.hidden = !text;
  }

  function setHidden(row, hide, button) {
    button.disabled = true;
    var ids = [row.id].concat(row.copy_ids || []);
    fetch("/api/hidden", {
      method: "POST",
      headers: { "Content-Type": "application/json", "X-Panel-Token": TOKEN },
      body: JSON.stringify({ ids: ids, hidden: hide })
    }).then(function (response) {
      if (!response.ok) throw new Error(response.status);
      return response.json();
    }).then(function () {
      row.status = hide ? "hidden" : row.base_status;
      showNotice(hide ? "Silindi: " + (row.title || "ilan") +
        " (Silinen sekmesinden geri alabilirsin)" : "");
      render();
    }).catch(function () {
      button.disabled = false;
      showNotice("Kaydedilemedi. Panel sunucusu kapanmış olabilir: paneli masaüstü kısayolundan yeniden aç.");
    });
  }

  function renderRows() {
    var rows = sortRows(filtered(false));
    var body = $("rows");
    body.textContent = "";
    rows.forEach(function (r) {
      body.appendChild(mainRow(r));
      if (state.open[r.id]) body.appendChild(detailRow(r));
    });
    if (!rows.length) {
      var tr = el("tr"), td = el("td", "empty", "Bu filtrelerle ilan yok.");
      td.colSpan = COLS; tr.appendChild(td); body.appendChild(tr);
    }
    $("shown").textContent = rows.length + " ilan gösteriliyor";
    document.querySelectorAll("th button[data-sort]").forEach(function (b) {
      b.setAttribute("aria-sort", b.dataset.sort === state.sort ?
        (state.dir > 0 ? "ascending" : "descending") : "none");
    });
  }

  function render() { renderSummary(); renderTabs(); renderRows(); }

  document.querySelectorAll("th button[data-sort]").forEach(function (b) {
    b.addEventListener("click", function () {
      var key = b.dataset.sort;
      if (state.sort === key) state.dir = -state.dir;
      else {
        state.sort = key;
        state.dir = (key === "score" || key === "added" || key === "opportunity") ? -1 : 1;
      }
      renderRows();
    });
  });
  ["q", "district", "rooms", "maxPrice", "maxMetro", "onlyNew", "onlyDrop", "onlyFurnished", "onlyCheap"]
    .concat(PLACES.map(function (p) { return "max_" + p.key; }))
    .forEach(function (id) { $(id).addEventListener("input", render); });
  $("reset").addEventListener("click", function () {
    $("filters").reset(); render();
  });

  if (!TOKEN) $("actionHead").remove();

  function renderSummary() {
    var counts = { match: 0, check: 0, rejected: 0, hidden: 0 };
    ROWS.forEach(function (r) { counts[r.status] += 1; });
    $("sub").textContent = "Güncellendi: " + DATA.generated + " · " +
      counts.match + " uygun, " + counts.check + " kontrol edilecek, " +
      counts.rejected + " elenen" +
      (counts.hidden ? ", " + counts.hidden + " silinen" : "");
  }
  $("foot").textContent = "Siteden kalkmamış ilanlar (son 14 günde görülenler). " +
    "Metro ve yolculuk süreleri ilan konumundan tahmin edilir (raylı sistem + yürüme/otobüs; ±10 dk). " +
    "Fırsat puanı: ulaşım, emsal fiyatı ve puanın birleşimi. " +
    (TOKEN ? "Silinen ilanlar bir daha raporlanmaz; Silinen sekmesinden geri alınabilir." :
     "İlan silmek için paneli masaüstündeki \u201cKiralık İlan Paneli\u201d kısayolundan aç.");

  render();
})();
</script>
</body>
</html>
"""
