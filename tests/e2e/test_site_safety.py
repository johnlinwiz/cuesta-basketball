"""The page only loads its own data, treats data as text, and survives a blocked library."""
import csv
import io
import json

import pytest
from playwright.sync_api import expect

from conftest import CDN


@pytest.mark.parametrize("team", ["//other.example/x", "https://other.example", "../secret", "MBB%2F..", "a" * 40])
def test_team_must_be_a_plain_key(make_page, team):
    page, net = make_page(mobile=False, hash=f"?team={team}")
    expect(page.locator("#tbl-b tr").first).to_be_visible()                 # falls back to the men's schedule
    asked = [r for r in net.requests if "events.json" in r]
    assert asked and asked[0].split("?")[0].endswith("/mbb/events.json"), asked
    assert not [r for r in net.requests if "other.example" in r.split("?")[0]]


def test_data_is_never_markup_or_a_script_link(make_page, events_json):
    data = json.loads(json.dumps(events_json))
    for e in data["events"]:
        e["extendedProps"]["map"] = '"><b class="injected">x</b>'
        e["extendedProps"]["video"] = "javascript:void 0"
        for r in e["extendedProps"]["results"]:
            r["boxscore"] = 'https://ok.example/"><b class="injected">x</b>'
    page, _ = make_page(mobile=False, data=data)
    page.click("#tbl-b button.link:has-text('Gavilan')")
    expect(page.locator("#dlg")).to_be_visible()
    expect(page.locator(".injected")).to_have_count(0)
    assert page.eval_on_selector_all("a[href]", "els => els.filter(a => a.protocol === 'javascript:').length") == 0


def test_no_csp_violations_in_normal_use(make_page):
    page, _ = make_page(mobile=False, init_script="window.csp = []; document.addEventListener('securitypolicyviolation', e => csp.push(e.violatedDirective + ' ' + e.blockedURI))")
    for b in ("#m-map", "#m-cal", "#m-stats", "#m-tbl"):
        page.click(b); page.wait_for_timeout(200)
    assert page.evaluate("csp") == []


@pytest.mark.parametrize("lib, button, box, word", [("fullcalendar", "#m-cal", "#cal", "calendar"), ("leaflet.js", "#m-map", "#map", "map")])
def test_blocked_library_only_costs_its_own_view(make_page, monkeypatch, lib, button, box, word):
    for url in [u for u in CDN if lib in u and u.endswith(".js")]:
        monkeypatch.setitem(CDN, url, ("leaflet.css", "text/css"))          # wrong bytes: SRI refuses the script
    page, _ = make_page(mobile=False)
    expect(page.locator("#tbl-b tr").first).to_be_visible()
    page.click(button)
    expect(page.locator(box)).to_contain_text(f"{word} couldn't load")
    page.click("#m-stats")
    expect(page.locator("table.season")).to_be_visible()


def test_csv_matches_the_best_view_on_screen(make_page, stats_json):
    from test_site_stats import season_names, with_extra
    page, _ = make_page(mobile=False, hash="#stats", stats=with_extra(stats_json, featured=["Cy Guard"]))   # Rebounding
    rows = list(csv.DictReader(io.StringIO(page.evaluate("statsCsv()"))))
    assert [r["Player"] for r in rows] == season_names(page)
    page.evaluate("ST = { ...ST_DEFAULT, view: 'auto' }; const real = stFor; stFor = t => ({ ...viewState('bench'), view: 'auto' }); renderStats()")
    rows = list(csv.DictReader(io.StringIO(page.evaluate("statsCsv()"))))
    assert [r["Player"] for r in rows] == season_names(page)
    assert {r["Player"]: r["GP"] for r in rows}["Cy Guard"] == "1"          # bench games only, like the table
