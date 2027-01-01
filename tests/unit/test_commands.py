"""Command-line entry points and the thin wrappers around curl / gh, with the outside world faked."""
import json
import subprocess

import pytest
import yaml

import build
import check_feed
import common
import drive_times
import fetch_results
import fetch_stats
import gh
import import_schedule
import sync_issues
from helpers import read
from test_feed import cal, vevent
from test_stats import page


def curl(monkeypatch, mod, body="", code="200", rc=0):
    """Fake the curl subprocess; returns the list of commands."""
    calls = []

    def run(cmd, **k):
        calls.append(cmd)
        out = body + (f"\n{code}" if any("%{http_code}" in c for c in cmd) else "")
        if k.get("check") and rc:
            raise subprocess.CalledProcessError(rc, cmd)
        return subprocess.CompletedProcess(cmd, rc, out, "boom" if rc else "")
    monkeypatch.setattr(mod.subprocess, "run", run)
    return calls


# ---------------------------------------------------------------- fetching
def test_feed_fetch(monkeypatch):
    curl(monkeypatch, check_feed, cal())
    assert check_feed.fetch_feed("https://x.example").startswith("BEGIN:VCALENDAR")
    curl(monkeypatch, check_feed, "<html>blocked</html>")
    with pytest.raises(RuntimeError, match="feed fetch failed"):
        check_feed.fetch_feed("https://x.example")


def test_results_page_fetch(monkeypatch):
    curl(monkeypatch, fetch_results, '<div class="event-row">')
    assert "event-row" in fetch_results.fetch("https://x.example")
    curl(monkeypatch, fetch_results, "", code="202")
    with pytest.raises(RuntimeError, match="202"):
        fetch_results.fetch("https://x.example")


def test_stats_curl_and_missing_browser(monkeypatch):
    curl(monkeypatch, fetch_stats, "<html>x</html>", code="200")
    assert fetch_stats.fetch("https://x.example") == "<html>x</html>"
    monkeypatch.setattr(fetch_stats, "curl", lambda u: ("202", ""))
    for err, msg in ((ImportError("playwright"), "install playwright"), (ValueError("timeout"), "browser fallback failed")):
        monkeypatch.setattr(fetch_stats, "browser_fetch", lambda u, e=err: (_ for _ in ()).throw(e))
        with pytest.raises(RuntimeError, match=msg):
            fetch_stats.fetch("https://x.example")


def test_one_teams_stats_failing_does_not_stop_the_other(monkeypatch, capsys):
    done = []
    monkeypatch.setattr(fetch_stats, "teams", lambda: ["mbb", "wbb"])
    monkeypatch.setattr(fetch_stats, "run", lambda k, force: done.append((k, force)) if k == "wbb" else 1 / 0)
    assert fetch_stats.main(["x", "--force"]) == 0
    assert done == [("wbb", True)] and "::warning::mbb" in capsys.readouterr().out


def test_gh_api(monkeypatch):
    calls = curl(monkeypatch, gh, '{"number": 5}')
    assert gh.api("issues", "POST", {"title": "x"}) == {"number": 5}
    assert calls[0][:4] == ["gh", "api", "-X", "POST"] and "--input" in calls[0] and calls[0][-3].endswith("/issues")
    curl(monkeypatch, gh, "")
    assert gh.api("/user") is None and gh.api("issues", paginate=True) == []
    curl(monkeypatch, gh, rc=1)
    with pytest.raises(RuntimeError, match="boom"):
        gh.api("issues")


# ---------------------------------------------------------------- results CLI
def test_results_cli(monkeypatch, capsys, offline_sources):
    run = lambda *a: (monkeypatch.setattr("sys.argv", ["fetch_results.py", *a]), fetch_results.main())[1]
    assert run("--feed", "https://x.example/feed") == 0
    assert "scored games in feed" in capsys.readouterr().out
    assert run("--url", "https://www.cuestaathletics.com/sports/mbkb/2025-26/schedule") == 0
    assert "[box]" in capsys.readouterr().out
    assert run("--url", "https://www.cccaasports.org/sports/mbkb/2025-26/teams/cuesta?view=schedule") == 0
    assert "with scores" in capsys.readouterr().out


# ---------------------------------------------------------------- schedule-drift issue
class FakeGhCli:
    def __init__(self, existing=None):
        self.existing, self.calls = existing or [], []

    def __call__(self, *args, input=None):
        self.calls.append(args)
        return {"list": json.dumps(self.existing), "create": "https://github.com/o/r/issues/77"}.get(args[1], "") if args[0] == "issue" else ""

    def did(self, *words):
        return [c for c in self.calls if c[:len(words)] == words]


SCHED = {"key": "mbb", "short": "MBB", "team": "Cuesta", "notify": ["owner"]}


def test_drift_issue_life_cycle(monkeypatch):
    def sync(rows, existing=None):
        fake = FakeGhCli(existing); monkeypatch.setattr(check_feed, "gh", fake)
        check_feed.sync_issue(rows, SCHED, "https://feed.example")
        return fake
    f = sync(["➕ new game"])
    body = f.did("issue", "create")[0][-1]
    assert "➕ new game" in body and "@owner" in f.did("issue", "comment", "77")[0][-1]
    same = [{"number": 77, "body": body}]
    assert not [c for c in sync(["➕ new game"], same).calls if c[1] != "list"]          # unchanged: silent
    f = sync(["➕ other"], same)
    assert f.did("issue", "edit", "77") and f.did("issue", "comment", "77")
    f = sync([], same)
    assert f.did("issue", "close", "77")
    assert not [c for c in sync([]).calls if c[1] != "list"]


def test_drift_check_opens_an_issue_only_when_asked(season_root, monkeypatch, capsys):
    text = read("league.ics")
    monkeypatch.setattr(check_feed, "fetch_feed", lambda url: text)
    seen = []
    monkeypatch.setattr(check_feed, "sync_issue", lambda *a: seen.append(a))
    monkeypatch.setattr("sys.argv", ["check_feed.py"]); check_feed.main()
    assert not seen and "feed games" in capsys.readouterr().out
    monkeypatch.setattr("sys.argv", ["check_feed.py", "--issue"]); check_feed.main()
    assert len(seen) == 1
    capsys.readouterr()
    monkeypatch.setattr(check_feed, "diff", lambda *a: [("moved", "Alpha")]); check_feed.main()
    assert "1 difference(s)" in (out := capsys.readouterr().out) and "Alpha" in out       # each one is listed in the log
    monkeypatch.setattr(check_feed, "fetch_feed", lambda url: 1 / 0); check_feed.main()
    assert "::warning::schedule feed check skipped" in capsys.readouterr().out


def test_drift_gh_wrapper(monkeypatch):
    curl(monkeypatch, check_feed, " ok ")
    assert check_feed.gh("issue", "list") == "ok"
    curl(monkeypatch, check_feed, rc=1)
    with pytest.raises(RuntimeError, match="boom"):
        check_feed.gh("issue", "list")


# ---------------------------------------------------------------- drive times
OSRM = json.dumps({"code": "Ok", "routes": [{"distance": 160934.4, "duration": 5400}]})


def test_drive_times(season_root, monkeypatch):
    monkeypatch.setattr(drive_times, "ROOT", season_root)
    monkeypatch.setattr(drive_times.time, "sleep", lambda s: None)
    calls = curl(monkeypatch, drive_times, OSRM)
    monkeypatch.setattr("sys.argv", ["drive_times.py"]); drive_times.main()
    cfg = yaml.safe_load((season_root / "data/venues.yaml").read_text())
    times = json.loads((season_root / "data/drive_times.json").read_text())
    assert set(times) == set(cfg["venues"])
    assert all(t == {"miles": 100, "minutes": 90} for v in times.values() for t in v.values())
    n = len(calls)
    monkeypatch.setattr("sys.argv", ["drive_times.py", "--pairs"]); drive_times.main()
    assert len(calls) == n                                                  # pairs are cached
    curl(monkeypatch, drive_times, json.dumps({"code": "NoRoute"}))
    with pytest.raises(RuntimeError, match="OSRM"):
        drive_times.route({"lon": 0, "lat": 0}, {"lon": 1, "lat": 1})


def test_back_to_back_pairs_are_routed_once(season_root, monkeypatch):
    p = season_root / "data/schedule.yaml"; s = yaml.safe_load(p.read_text())
    keys = list(yaml.safe_load((season_root / "data/venues.yaml").read_text())["venues"])[:2]
    s["games"] = [{"date": f"2026-12-0{d}", "time": "13:00", "opponent": o, "site": "away", "venue": v, "type": "non-conference"}
                  for d, o, v in ((1, "A", keys[0]), (2, "B", keys[1]), (3, "C", keys[1]))]
    p.write_text(yaml.safe_dump(s))
    monkeypatch.setattr(drive_times, "ROOT", season_root); monkeypatch.setattr(drive_times.time, "sleep", lambda s: None)
    calls = curl(monkeypatch, drive_times, OSRM)
    drive_times.fill_pairs(); drive_times.fill_pairs()
    assert len(calls) == 1
    pairs = json.loads((season_root / "data/drive_pairs.json").read_text())
    assert pairs[common.pair_key(*keys)] == {"miles": 100, "minutes": 90}
    assert pairs[common.pair_key(keys[1], keys[1])] == {"miles": 0, "minutes": 0}


# ---------------------------------------------------------------- importing a new season
def event_row(classes, date, team, site, status="", notes=""):
    return (f'<div class="event-row {classes}"><div class="date" title="Sat. {date}"></div><span class="team-name">{team}</span>'
            f'<div class="status">{status}</div><div class="notes">{notes}</div><a href="#" class="venue" title="{site}"></a></div>')


def test_import_schedule(season_root, monkeypatch, capsys, tmp_path):
    monkeypatch.setattr(import_schedule, "ROOT", season_root)
    html = "".join([event_row("", "November 07, 2026", "Diablo Valley", "Home", "3:00 PM PST"),
                    event_row("conf", "January 06, 2027", "Nowhere State", "Away", "7:00 PM PST", "Gym B"),
                    event_row("exhibition", "October 17, 2026", "Mapped", "Away", "", "Scrimmage"),
                    event_row("", "December 18, 2026", "Holiday Classic", "Neutral"),
                    '<div class="event-row "><a href="#" class="venue" title="Home"></a>'])
    f = tmp_path / "saved.html"; f.write_text(html)
    import_schedule.main(["x", str(f), "Mapped=cuesta"])
    out = capsys.readouterr().out
    games = yaml.safe_load(out)["games"]
    assert [(g["opponent"], g.get("time"), g["venue"], g["type"]) for g in games] == [
        ("Diablo Valley", "15:00", "cuesta", "non-conference"), ("Nowhere State", "19:00", "TODO", "conference"),
        ("Mapped", None, "cuesta", "scrimmage")]
    assert games[1]["notes"] == "Gym B" and "notes" not in games[2]
    assert "# wrapper: 2026-12-18 Holiday Classic" in out and "# TODO venue" in out
    curl(monkeypatch, import_schedule, html); import_schedule.main(["x", "https://x.example/schedule"])
    assert "Diablo Valley" in capsys.readouterr().out
    curl(monkeypatch, import_schedule, "", code="202")
    with pytest.raises(RuntimeError, match="202"):
        import_schedule.main(["x", "https://x.example/schedule"])


# ---------------------------------------------------------------- every optional field, everywhere it is shown
def test_optional_fields_reach_issue_reminder_readme_and_calendar(season_root, monkeypatch):
    import daily
    p = season_root / "data/schedule.yaml"; s = yaml.safe_load(p.read_text())
    base = {"date": "2030-01-05", "time": "19:00", "site": "away", "venue": "away", "type": "conference"}
    s["games"] = [
        {**base, "opponent": "Alpha", "video": "https://v.example/1", "audio": "https://a.example/1", "stats": "https://s.example/1",
         "notes": "Bring snacks", "site_confirmed": False},
        {**base, "date": "2030-01-08", "opponent": "Beta", "live_stats": True},
        {"date": "2030-02-01", "end_date": "2030-02-03", "opponent": "Gamma Tournament", "site": "neutral", "venue": "neutral", "type": "tournament"}]
    p.write_text(yaml.safe_dump(s))
    (season_root / "data/issues.json").write_text(json.dumps({"2030-01-05-alpha": 1}))
    sched, _, _, (a, b, c) = common.load()
    issue, remind = sync_issues.body_for(a, sched), daily.reminder_body(a, 1, ["me"])
    for text in (issue, remind):
        assert all(x in text for x in ("https://v.example/1", "https://a.example/1", "https://s.example/1", "⚠️" if text is remind else "[!WARNING]"))
    assert "Bring snacks" in issue
    assert "Live stats" in sync_issues.body_for(b, sched) and "Live stats available" in daily.reminder_body(b, 2, [])
    assert "TBA" in sync_issues.body_for(c, sched)
    build.main()
    readme, calendar = (season_root / "README.md").read_text(), (season_root / "CALENDAR.md").read_text()
    assert all(x in readme for x in ("https://v.example/1", "https://a.example/1", "https://s.example/1", "Bring snacks"))
    assert "Gamma" in calendar
    assert "Bring snacks" in "".join(l[1:] if l.startswith(" ") else l for l in next((season_root / "docs").glob("*.ics")).read_text().split("\n"))


# ---------------------------------------------------------------- every team gets its turn; rows nobody can read are skipped
@pytest.mark.parametrize("name", ["check_feed", "daily", "fetch_results"])
def test_every_team_is_run(monkeypatch, capsys, name):
    mod, ran = __import__(name), []
    monkeypatch.setattr(mod, "teams", lambda: ["mbb", "wbb"])
    monkeypatch.setattr(mod, "run", lambda team: ran.append(team) or 0)
    monkeypatch.setattr(mod.sys, "argv", [name]) if hasattr(mod, "sys") else None
    assert mod.main() == 0
    assert ran == ["mbb", "wbb"] and "== wbb" in capsys.readouterr().out


def test_unreadable_rows_are_skipped():
    row = event_row("", "January 5, 2030", "Alpha", "away")
    odd = row.replace('class="team-name"', 'class="tba"')
    (boxed,) = fetch_results.parse_page(row.replace('<div class="event-row "', '<div class="event-row " data-boxscore="/b/1.xml"'), "https://x.example")
    assert boxed["boxscore"] == "https://x.example/b/1.xml"
    assert len(fetch_results.parse_page(row + odd, "https://x.example")) == 1
    league = ('<tr><td class="text-nowrap text-start">{}</td><td class="text-nowrap">at Alpha</td>'
              '<td class="text-nowrap text-center">W, 70-60</td></tr>')
    rows = fetch_results.parse_league_page(league.format("Jan 5") + league.format("Totals"), "https://x.example", "2029-30")
    assert [(r["opponent"], str(r["date"])) for r in rows] == [("Alpha", "2030-01-05")]
    feed = check_feed.parse_feed(cal(vevent("20300105", "(Men's Basketball) Cuesta photo day")), sport="Men's Basketball")
    assert feed == []
    short = '<table><caption>Cuesta</caption><tr><th><a class="player-name">A B</a></th><td>1</td></tr></table>'
    assert fetch_stats.parse_box(short) == []
    bio = '<tr><td>{}</td><td><a href="/sports/bios/a_b">A B</a></td><td>G</td><td>{}</td></tr>'
    (player,) = fetch_stats.parse_roster(bio.format("12", "6-1"))
    assert (player["no"], player["pos"], player["name"]) == ("12", "", "A B")


def test_player_who_did_not_play():
    import daily
    assert daily.stat_line({"min": 0}) == "did not play"


def test_channel_that_rarely_streams_is_flagged(season_root):
    p = season_root / "data/venues.yaml"; v = yaml.safe_load(p.read_text())
    _, _, _, events = common.load()
    e = next(e for e in events if e.video_is_channel)
    v["venues"][e.venue_key]["stream_uncertain"] = True
    p.write_text(yaml.safe_dump(v))
    again = next(x for x in common.load()[3] if x.id == e.id)
    assert again.video_uncertain and again.video_label.endswith("(may not be streamed)")


def test_no_score_has_no_label():
    assert common.result_label(None) == "" and common.result_label({"games": []}) == ""


def test_legs_need_a_known_route(season):
    a, b = season[3][:2]
    assert build.from_prev(None, b, {}, False) is None
    assert build.from_prev(a, b, {}, False) is None
    leg = build.from_prev(a, b, {common.pair_key(a.venue_key, b.venue_key): {"minutes": 90, "miles": 70}}, True)
    assert (leg["minutes"], leg["miles"]) == (90, 70) and a.matchup in leg["title"]


@pytest.mark.parametrize("day,when", [("2030-01-05", "today"), ("2030-01-04", "tomorrow"), ("2030-01-01", "in 4 days")])
def test_readme_and_calendar_show_record_scores_and_next_game(season_root, monkeypatch, day, when):
    import datetime as dt
    p = season_root / "data/schedule.yaml"; s = yaml.safe_load(p.read_text())
    base = {"time": "19:00", "site": "away", "venue": "away", "type": "conference"}
    s["games"] = [{**base, "date": "2029-12-01", "opponent": "Alpha"}, {**base, "date": "2030-01-05", "opponent": "Beta"}]
    p.write_text(yaml.safe_dump(s))
    (season_root / "data/results.json").write_text(json.dumps({"2029-12-01-alpha": {"outcome": "W", "us": 70, "them": 60}}))
    sched, venues, drive, events = common.load()
    text = build.build_readme(sched, venues, drive, events, {}, dt.date.fromisoformat(day))
    assert "**Record: 1-0" in text and "W 70-60" in text and f"Next up ({when})" in text
    assert "W 70-60" in build.build_calendar_md(sched, events, {}, dt.date.fromisoformat(day))
