"""Player stats in the browser: the Stats view (sorting, filters, column groups, leaders, URL state),
box scores in the game pop-up, the player pop-up (highs, chart, log), compare, CSV, following.

Fixture (conftest.stats_json): Gavilan (away, minutes recorded) and Sequoias (home, no minutes).
Ann Star 20+30 pts, FT 5-6; Cy Guard 12+5 pts, FT 1-1 (too few to rank), started only at Gavilan;
Bo Bench dressed but didn't play; Di Rookie is on the roster only."""
import json
import re

import pytest
from playwright.sync_api import expect

from pagetools import horizontal_overflow

FOLLOW = "cuesta-follow"
COL = {"no": 2, "pos": 3, "gp": 4, "gs": 5, "min": 6, "pts": 7, "reb": 8, "ast": 9, "fgp": 13, "ftp": 15}   # Basic group


def season_names(page):
    return page.locator("table.season tbody td.pl button.link").all_inner_texts()


def cell(page, name, col):
    row = page.locator("table.season tbody tr", has=page.locator(f"button.link:text-is('{name}')"))
    return row.locator("td").nth(COL[col])


def view(page):
    """The stat view picked in "Show"."""
    return page.eval_on_selector("#st-view", "s => s.selectedOptions[0].textContent")


def filters(page):
    if page.locator("#st-filters").is_hidden():
        page.click("#st-more")


def stats_url(page):
    return page.evaluate("location.hash")


@pytest.mark.parametrize("mobile", [True, False], ids=["phone", "desktop"])
def test_stats_view(make_page, mobile):
    page, _ = make_page(mobile=mobile, hash="#stats")
    expect(page.locator("#view-stats")).to_be_visible()
    expect(page.locator("#view-tbl")).to_be_hidden()
    expect(page.locator("#m-stats")).to_have_class("on")
    # per game, by points; players who haven't played sort last
    assert season_names(page) == ["Ann Star", "Cy Guard", "Bo Bench", "Di Rookie"]
    assert cell(page, "Ann Star", "pts").inner_text() == "25.0"          # (20+30)/2
    assert cell(page, "Ann Star", "min").inner_text() == "30.0"          # only the game with minutes counts
    assert cell(page, "Ann Star", "fgp").inner_text() == "54.3"          # 19/35
    assert cell(page, "Cy Guard", "gs").inner_text() == "1"
    assert cell(page, "Ann Star", "pos").inner_text() == "G"
    expect(page.locator("table.season tbody tr").last).to_contain_text("—")
    expect(page.locator("table.season tbody tr").first).to_contain_text("Sophomore · 6-1")
    page.click("[data-st-mode=tot]")
    assert cell(page, "Ann Star", "pts").inner_text() == "50"
    if mobile:   # the wide table scrolls inside its box; the page itself never scrolls sideways
        assert not horizontal_overflow(page)


def test_sorting(make_page):
    page, _ = make_page(mobile=False, hash="#stats")
    page.click("table.season th[data-col=reb]")
    assert season_names(page)[0] == "Cy Guard"                          # 15 reb
    expect(page.locator("table.season th[data-col=reb]")).to_have_attribute("aria-sort", "descending")
    page.click("table.season th[data-col=reb]")                         # again: ascending, non-players still last
    assert season_names(page)[:2] == ["Ann Star", "Cy Guard"] and season_names(page)[-1] in ("Bo Bench", "Di Rookie")
    page.click("table.season th[data-col=name]")                        # by last name, everyone included
    assert season_names(page) == ["Bo Bench", "Cy Guard", "Di Rookie", "Ann Star"]
    page.click("table.season th[data-col=no]")
    assert season_names(page) == ["Ann Star", "Bo Bench", "Cy Guard", "Di Rookie"]   # 2, 5, 10, 21


def test_shooting_needs_a_real_sample(make_page):
    """Cy's 1-for-1 FT (100%) is faded and ranks below Ann's 5-for-6 (83.3%)."""
    page, _ = make_page(mobile=False, hash="#stats/sort=ftp")
    assert season_names(page)[:2] == ["Ann Star", "Cy Guard"]
    expect(cell(page, "Cy Guard", "ftp")).to_have_text("100.0")
    expect(cell(page, "Cy Guard", "ftp")).to_have_class("weak")
    expect(cell(page, "Ann Star", "ftp")).not_to_have_class("weak")


def test_filters_and_shareable_url(make_page):
    page, _ = make_page(mobile=False, hash="#stats/site=home&sort=reb")
    expect(page.locator("#st-site")).to_have_value("home")
    expect(page.locator("#st-body h2")).to_contain_text("1 game")
    assert season_names(page)[0] == "Cy Guard" and cell(page, "Ann Star", "pts").inner_text() == "30.0"
    filters(page)
    expect(page.locator("#st-reset")).to_be_visible()
    page.select_option("#st-site", "all")
    page.select_option("#st-role", "starter")
    assert "role=starter" in stats_url(page) and "site" not in stats_url(page)
    assert cell(page, "Cy Guard", "gp").inner_text() == "1"            # started only at Gavilan
    page.click("#st-reset")
    assert stats_url(page) == "#stats/view=custom&sort=reb"
    expect(page.locator("#st-reset")).to_be_hidden()
    page.select_option("#st-games", "conf")                            # no conference games yet
    expect(page.locator("#st-body")).to_contain_text("No games match these filters.")


def test_each_view_brings_its_columns(make_page):
    page, _ = make_page(mobile=False, hash="#stats")
    page.select_option("#st-view", "scoring")
    expect(page.locator("table.season thead")).to_contain_text("FTM-A")
    page.select_option("#st-view", "efficiency")
    expect(page.locator("table.season thead")).to_contain_text("eFG%")
    page.select_option("#st-view", "per40")
    expect(page.locator("table.season th.on")).to_have_text("Pts/40")
    assert "view=per40" in stats_url(page)


def test_filters_fold_away_but_say_when_active(make_page):
    page, _ = make_page(mobile=True, hash="#stats")
    expect(page.locator("#st-filters")).to_be_hidden()
    expect(page.locator("#st-more")).to_have_text("Filters")
    filters(page)
    expect(page.locator("#st-more")).to_have_attribute("aria-expanded", "true")
    page.select_option("#st-site", "home"); page.select_option("#st-role", "starter")
    expect(page.locator("#st-more")).to_have_text("Filters · 2")
    page.click("#st-more")
    expect(page.locator("#st-filters")).to_be_hidden()
    expect(page.locator("#st-more")).to_have_text("Filters · 2")
    top = page.locator("#st-body").bounding_box()["y"]
    assert top < 260, f"stats start {top:.0f}px down a phone screen"


def test_leaders(make_page):
    page, _ = make_page(mobile=False, hash="#stats")
    cards = page.locator(".leaders .ld")
    expect(cards.nth(0)).to_contain_text("Points")
    expect(cards.nth(0).locator("li").first).to_contain_text("Star")
    expect(cards.nth(0).locator("li").first).to_contain_text("25.0")
    expect(cards.nth(1).locator("li").first).to_contain_text("Guard")    # 7.5 reb/game
    cards.nth(2).locator("button.link").first.click()                   # a leader opens the player
    expect(page.locator("#d-title")).to_have_text("#2 Ann Star")


def test_player_popup(make_page):
    page, _ = make_page(mobile=True, hash="#stats")
    page.click("table.season button.link:text-is('Ann Star')")
    dlg = page.locator("#dlg")
    expect(dlg.locator("#d-title")).to_have_text("#2 Ann Star")
    expect(dlg.locator("#d-sub")).to_contain_text("Pasadena, CA / Muir")
    expect(dlg).to_contain_text("25.0 pts · 3.0 reb · 4.0 ast per game")
    expect(dlg).to_contain_text("Season highs: 30 pts (vs Sequoias) · 4 reb (@ Gavilan) · 5 ast (vs Sequoias)")
    expect(dlg.locator(".pchart path.bar")).to_have_count(2)
    expect(dlg.locator(".pchart text.v")).to_have_text("30")             # only the high is labelled
    dlg.locator(".pchart rect.hit").nth(0).click()
    expect(dlg.locator(".pc-read")).to_contain_text("Gavilan: 20 pts")
    expect(dlg.locator("table.st tbody tr")).to_have_count(2)
    expect(dlg.locator("table.st b.hi")).to_have_text(["4", "30", "5"])  # reb high @ Gavilan; pts + ast vs Sequoias
    page.click("#d-follow")
    expect(page.locator("#d-follow")).to_have_text("★ Following")
    expect(page.locator("table.season tr.fol")).to_contain_text("Ann Star")


def test_compare(make_page):
    page, _ = make_page(mobile=False, hash="#stats")
    page.click("#st-compare")
    sels = page.locator(".cmp-pick select")
    expect(sels).to_have_count(3)
    expect(page.locator("table.cmp thead")).to_contain_text("Ann Star")   # default: top scorers
    expect(page.locator("table.cmp thead")).to_contain_text("Cy Guard")
    pts = page.locator("table.cmp tr", has=page.locator("th:text-is('Pts')"))
    expect(pts.locator("td b")).to_have_text("25.0")                     # best in bold
    to = page.locator("table.cmp tr", has=page.locator("th:text-is('TO')"))
    expect(to.locator("td")).to_have_count(2)
    sels.nth(1).select_option(label="Ann Star")                          # duplicate pick collapses
    expect(page.locator("table.cmp thead th")).to_have_count(2)
    page.keyboard.press("Escape")
    page.click("table.season button.link:text-is('Cy Guard')")
    page.click("#d-compare")                                             # from a player: that player first
    expect(page.locator("table.cmp thead th").nth(1)).to_have_text("Cy Guard")


def test_csv_download(make_page):
    page, _ = make_page(mobile=False, hash="#stats/site=away")
    with page.expect_download() as dl:
        page.click("#st-csv")
    assert dl.value.suggested_filename == "cuesta-team-stats-per-game-away.csv"
    rows = open(dl.value.path()).read().strip().split("\n")
    head = rows[0].split(",")
    assert head[:3] == ["Team", "#", "Player"] and "TS%" in head and "PTS/40" in head
    assert len(rows) == 1 + 4
    ann = dict(zip(head, rows[1].split(",")))
    assert ann["Player"] == "Ann Star" and ann["PTS"] == "20.0" and ann["FT%"] == "75.0"


def test_follow_a_player(make_page):
    page, _ = make_page(mobile=False, hash="#stats")
    page.click("table.season button.star[data-name='Cy Guard']")
    expect(page.locator("table.season tr.fol")).to_contain_text("Cy Guard")
    assert json.loads(page.evaluate(f"localStorage.getItem('{FOLLOW}')")) == ["|Cy Guard"]
    # schedule rows: top scorers for every box score, plus the followed player's own line
    page.click("#m-tbl")
    row = page.locator("#tbl-b tr", has=page.locator("button.link", has_text="Gavilan"))
    expect(row.locator(".box-lines")).to_contain_text("🏀 Star 20 · Guard 12")
    expect(row.locator(".box-lines .me")).to_have_text("⭐ Cy Guard: 12 pts · 6 reb · 1 ast · 25 min")
    seq = page.locator("#tbl-b tr", has=page.locator("button.link", has_text="Sequoias"))
    expect(seq.locator(".box-lines .me")).to_have_text("⭐ Cy Guard: 5 pts · 9 reb · 0 ast")   # no minutes recorded
    page.reload()                                                        # remembered on this device
    page.locator("#next:not(:has-text('Loading'))").wait_for(state="attached")
    expect(page.locator("#tbl-b .box-lines .me").first).to_contain_text("Cy Guard")
    page.click("#tbl-b button.link:has-text('Gavilan')")                 # unfollow from the game pop-up
    expect(page.locator("#dlg table.box tr.fol")).to_contain_text("Cy Guard")
    page.click("#dlg table.box button.star[data-name='Cy Guard']")
    expect(page.locator("#dlg table.box tr.fol")).to_have_count(0)
    expect(page.locator("#dlg")).to_be_visible()
    assert json.loads(page.evaluate(f"localStorage.getItem('{FOLLOW}')")) == []


def test_game_popup_box_score(make_page):
    page, _ = make_page(mobile=False)
    page.click("#tbl-b button.link:has-text('Gavilan')")
    box = page.locator("#dlg table.box")
    expect(box.locator("tbody tr")).to_have_count(3)
    expect(box.locator("tbody tr.dnp")).to_contain_text("DNP")
    assert box.locator("tfoot td").nth(3).inner_text() == "32"
    page.keyboard.press("Escape")
    page.click("#tbl-b button.link:has-text('Sequoias')")
    expect(page.locator("#dlg")).to_contain_text("minutes weren't recorded")
    expect(page.locator("#dlg table.box tbody tr").first.locator("td").nth(2)).to_have_text("—")
    page.keyboard.press("Escape")
    page.click("#tbl-b button.link:has-text('Reedley')")
    expect(page.locator("#dlg table.box")).to_have_count(0)


def test_no_stats_file_is_fine(make_page):
    page, _ = make_page(mobile=False, hash="#stats", stats=None)
    expect(page.locator("#st-body")).to_contain_text("No box scores yet")
    page.click("#m-tbl")
    expect(page.locator("#tbl-b .box-lines").first).to_contain_text("🏀")
    page.click("#tbl-b button.link:has-text('Gavilan')")
    expect(page.locator("#dlg table.box")).to_have_count(0)


def test_bad_state_is_ignored(make_page):
    page, _ = make_page(mobile=False, hash="#stats/sort=evil&site=moon&span=99",
                        init_script=f"localStorage.setItem('{FOLLOW}', '{{not json')")
    expect(page.locator("table.season tbody tr")).to_have_count(4)
    expect(page.locator("table.season th.on")).to_have_text("Pts")
    expect(page.locator("#st-site")).to_have_value("all")


# ---------- featured players (`follow:` in schedule.yaml -> stats.json "featured") ----------
def featured(stats_json, *names):
    return {**stats_json, "featured": list(names)}


def test_featured_players_are_followed_by_default(make_page, stats_json):
    page, _ = make_page(mobile=False, hash="#stats", stats=featured(stats_json, "cy guard"))   # case-insensitive
    spot = page.locator(".spot")
    expect(spot).to_have_count(1)
    expect(spot).to_contain_text("#10 Cy Guard")
    expect(spot.locator(".tile").first).to_contain_text("8.5")                # (12+5)/2 pts
    expect(spot.locator(".tile").first).to_contain_text("2nd of 2")
    expect(spot.locator(".sp-last")).to_contain_text("Sequoias")
    expect(spot.locator(".sp-last")).to_contain_text("5 pts · 9 reb · 0 ast")
    expect(spot.locator(".pchart path.bar")).to_have_count(2)
    expect(page.locator("table.season tr.fol")).to_contain_text("Cy Guard")
    page.click("#m-tbl")
    expect(page.locator("#tbl-b .box-lines .me").first).to_contain_text("⭐ Cy Guard: 12 pts")
    # nothing saved until this device makes its own choice
    assert page.evaluate("localStorage.getItem('cuesta-follow')") is None


def test_featured_players_cannot_be_unfollowed(make_page, stats_json):
    """Featured = always followed, even on a device whose saved list doesn't include them."""
    page, _ = make_page(mobile=False, hash="#stats", stats=featured(stats_json, "Cy Guard"),
                        init_script="localStorage.setItem('cuesta-follow', '[]')")
    expect(page.locator(".spot")).to_have_count(1)
    expect(page.locator(".spot .sp-feat")).to_have_text("⭐ Featured")
    expect(page.locator("table.season tr.fol .star.feat")).to_have_count(1)
    expect(page.locator("table.season button.star[data-name='Cy Guard']")).to_have_count(0)


def test_featured_player_who_has_not_played(make_page, stats_json):
    """Missing from a box score = did not play; the chart and log still cover every team game."""
    page, _ = make_page(mobile=False, hash="#stats", stats=featured(stats_json, "Bo Bench"))
    spot = page.locator(".spot")
    expect(spot).to_contain_text("Hasn't appeared in a game yet this season")
    expect(spot.locator(".sp-last")).to_contain_text("Sequoias")
    expect(spot.locator(".sp-last")).to_contain_text("DNP")
    expect(spot.locator(".pchart text", has_text="DNP")).to_have_count(2)
    spot.locator("[data-sp-log]").click()
    expect(page.locator("#dlg table.st tbody tr.dnp")).to_have_count(2)


def test_own_follows_add_to_featured(make_page, stats_json):
    """A device's own stars sit alongside the featured player; unstarring them leaves the featured one."""
    page, _ = make_page(mobile=False, hash="#stats", stats=featured(stats_json, "Cy Guard"),
                        init_script="if (!sessionStorage.x) { sessionStorage.x = 1; localStorage.setItem('cuesta-follow', '[\"|Ann Star\"]') }")
    expect(page.locator(".spot")).to_have_count(2)                             # Ann (own) + Cy (featured)
    page.click(".spot:has-text('Ann Star') button.star")
    expect(page.locator(".spot")).to_have_count(1)
    page.reload()
    page.locator("#next:not(:has-text('Loading'))").wait_for(state="attached")
    expect(page.locator(".spot")).to_contain_text("Cy Guard")
    expect(page.locator(".spot")).to_have_count(1)

def test_stat_views(make_page):
    page, _ = make_page(mobile=False, hash="#stats")
    expect(page.locator("#st-view option").first).to_have_text("📋 Overview")                          # no featured player: no "Best for"
    assert view(page) == "📋 Overview"
    page.select_option("#st-view", "rebounding")
    assert stats_url(page).startswith("#stats/view=rebounding")
    expect(page.locator("table.season th.on")).to_have_text("Reb")
    expect(page.locator("table.season thead")).to_contain_text("OReb")
    expect(page.locator("#st-body h2")).to_contain_text("💪 Rebounding")
    assert season_names(page)[0] == "Cy Guard"
    page.select_option("#st-view", "bench")                           # a filter preset
    expect(page.locator("#st-role")).to_have_value("bench")
    expect(page.locator("#st-body h2")).to_contain_text("only games off the bench")
    page.click("[data-st-mode=tot]")                                       # mode keeps the view
    assert view(page) == "🪑 Bench"
    page.click("table.season th[data-col=ast]")                            # a manual change -> Custom
    assert view(page) == "✎ Custom"
    expect(page.locator("#st-role")).to_have_value("bench")                # ...starting from what was shown
    page.reload()
    page.locator("#next:not(:has-text('Loading'))").wait_for(state="attached")
    expect(page.locator("table.season th.on")).to_have_text("Ast")         # the link reopens it


def with_extra(stats_json, **kw):
    """A 3rd player in both games (views rank only with 3+ players), bench both times."""
    extra = {"no": "33", "name": "Ed Extra", "pos": "Forward", "cl": "Freshman", "ht": "6-6", "home": ""}
    return {**stats_json, **kw, "roster": stats_json["roster"] + [extra],
            "games": [{**g, "lines": g["lines"] + [{**g["lines"][0], "name": "Ed Extra", "no": "33", "starter": False,
                                                    "pts": 1, "reb": 1, "ast": 0}]} for g in stats_json["games"]]}


def test_featured_player_gets_their_best_view(make_page, stats_json):
    """Bo Bench never played; Cy Guard: 2nd of 2 in points, 1st in rebounds -> Rebounding."""
    page, _ = make_page(mobile=False, hash="#stats", stats=with_extra(stats_json, featured=["Cy Guard"]))
    assert view(page) == "⭐ Best for Cy"
    expect(page.locator("#st-body h2")).to_contain_text("💪 Rebounding — best for Cy Guard: 1st of 3 in Reb")
    expect(page.locator(".spot .sp-best")).to_contain_text("Best view: 💪 Rebounding")
    assert stats_url(page) == "#stats"                                     # auto isn't written into the link
    page.select_option("#st-view", "overview")
    expect(page.locator("#st-body h2")).to_contain_text("📋 Overview")
    page.click(".spot .sp-best button")                                    # back to the player's best view
    assert view(page) == "💪 Rebounding"


def test_best_view_needs_half_the_players_games(make_page, stats_json):
    """Cy came off the bench in 1 of his 2 games: too thin a sample, so Bench can't be his best view;
    Ed Extra (bench both games) qualifies for it."""
    page, _ = make_page(mobile=False, hash="#stats", stats=with_extra(stats_json, featured=["Cy Guard"]))
    cy = page.evaluate("viewRanks(STATS.teams[0], 'Cy Guard').map(r => r.key)")
    ed = page.evaluate("viewRanks(STATS.teams[0], 'Ed Extra').map(r => r.key)")
    assert "rebounding" in cy and "bench" not in cy
    assert "overview" in ed



def test_team_switch_opens_stats_on_the_default_view(make_page, events_json, stats_json):
    from test_site import two_team
    page, net = make_page(mobile=False, hash="#stats/view=defense", data=two_team(events_json, "mbb"),
                          stats={**stats_json, "featured": ["Cy Guard"]})
    assert view(page) == "🛡️ Defense"
    net.events_json = two_team(events_json, "wbb")
    page.locator("#teams button").nth(1).click()
    page.wait_for_url(re.compile(r"\?team=wbb#stats$"))
    page.locator("#next:not(:has-text('Loading'))").wait_for(state="attached")
    assert view(page) == "⭐ Best for Cy"



def test_spotlight_chart_follows_the_best_view(make_page, stats_json):
    """Cy's best view is Rebounding: his chart plots rebounds by game, with his average and the high labelled."""
    page, _ = make_page(mobile=False, hash="#stats", stats=with_extra(stats_json, featured=["Cy Guard"]))
    chart = page.locator(".spot .pchart")
    expect(chart).to_have_attribute("data-view", "rebounding")
    expect(chart.locator("figcaption")).to_contain_text("Rebounds by game · 💪 Rebounding")
    expect(chart.locator("text.v")).to_have_text("9")                          # 6 then 9 rebounds
    expect(chart.locator("text.avg")).to_have_text("avg 7.5")
    chart.locator("rect.hit").nth(1).click()
    expect(chart.locator(".pc-read")).to_contain_text("Sequoias: 9 reb")


def test_bench_view_chart_greys_out_starts(make_page, stats_json):
    page, _ = make_page(mobile=False, hash="#stats", stats=with_extra(stats_json, featured=["Cy Guard"]))
    page.evaluate("document.querySelector('#st-body').innerHTML = statChart(playerLog(STATS.teams[0], 'Cy Guard'), 'bench')")
    chart = page.locator("#st-body .pchart")
    expect(chart.locator("path.bar.off")).to_have_count(1)                      # Gavilan: he started
    expect(chart.locator("figcaption")).to_contain_text("grey = started")
    expect(chart.locator("text.avg")).to_have_text("avg 5.0")                   # only the bench game counts


def test_points_only_box_score(make_page, stats_json):
    """A box score with points but no rebounds/assists at all: those count as unknown, not 0."""
    partial = [{**g, "lines": [{**l, **{k: 0 for k in ("oreb", "dreb", "reb", "ast", "stl", "blk", "to", "pf")}} for l in g["lines"]]}
               if g["event"] == "2026-10-31-sequoias" else g for g in stats_json["games"]]
    page, _ = make_page(mobile=False, hash="#stats", stats={**stats_json, "games": partial})
    assert cell(page, "Ann Star", "pts").inner_text() == "25.0"          # points: both games
    assert cell(page, "Ann Star", "reb").inner_text() == "4.0"           # rebounds: Gavilan only (not (4+0)/2)
    page.click("#m-tbl")
    seq = page.locator("#tbl-b tr", has=page.locator("button.link", has_text="Sequoias"))
    page.evaluate("FOLLOW.add('|Ann Star'); renderSeasonTable()")
    expect(seq.locator(".box-lines .me")).to_contain_text("30 pts (reb/ast not entered yet)")
    page.click("#tbl-b button.link:has-text('Sequoias')")
    expect(page.locator("#dlg")).to_contain_text("only points and shooting have been entered")
    expect(page.locator("#dlg table.box tbody tr").first.locator("td").nth(4)).to_have_text("—")


def test_columns_sort_from_the_keyboard(make_page):
    page, _ = make_page(mobile=False, hash="#stats")
    page.focus("th[data-col=reb] button"); page.keyboard.press("Enter")
    expect(page.locator("table.season th[data-col=reb]")).to_have_attribute("aria-sort", "descending")
    assert page.evaluate("document.activeElement.closest('th')?.dataset.col") == "reb"      # still there: Enter again reverses
    page.keyboard.press("Enter")
    expect(page.locator("table.season th[data-col=reb]")).to_have_attribute("aria-sort", "ascending")


@pytest.mark.parametrize("bad", ["sort=constructor", "cols=constructor", "view=toString"])
def test_mistyped_stats_link_still_opens(make_page, bad):
    page, _ = make_page(mobile=False, hash=f"#stats/{bad}")
    assert season_names(page)[0] == "Ann Star"
    page.click("#m-cal"); expect(page.locator("#cal .cmbb-ev").first).to_be_visible()


def test_unconfirmed_home_game_counts_as_home(make_page, events_json):
    data = json.loads(json.dumps(events_json))
    next(e for e in data["events"] if "Sequoias" in e["title"])["extendedProps"]["site"] = "Home?"
    page, _ = make_page(mobile=False, hash="#stats/site=home", data=data)
    assert cell(page, "Ann Star", "pts").inner_text() == "30.0"


def test_stats_that_fail_to_load_say_so(make_page):
    page, _ = make_page(mobile=False, hash="#stats", stats={"broken": True, "games": 5})
    expect(page.locator("#st-body")).to_contain_text("couldn't load")
