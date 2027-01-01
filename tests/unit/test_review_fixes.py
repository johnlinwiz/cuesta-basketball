"""Defects found by the Jan 2027 multi-model review."""
import datetime as dt
import json

import pytest

import check_feed
import common
import daily
import fetch_results
import fetch_stats
import gh
import sync_issues
from check_feed import parse_feed
from test_drift import ev, fd, run as drift
from test_feed import cal, vevent
from test_issues import fake_gh, marker, schedule  # noqa: F401 (fixtures)
from test_results import as_tournament, edit_games, results_json
from test_robustness import repos, sh  # noqa: F401 (fixture)
from test_stats import PARTIAL_BOX, Ev, followed_game, page, stats_env  # noqa: F401 (fixtures)

D = dt.date
STRANGER = {"login": "someone-else"}


# ---------------------------------------------------------------- who may set the hidden markers
def test_a_strangers_comment_cannot_block_a_reminder(fake_gh, schedule, season_root, monkeypatch):  # noqa: F811
    e = schedule[3][1]
    fake_gh.add_issue(2, marker(e.id))
    fake_gh.comments[2] = [{"body": "<!-- reminder:2d --><!-- result -->", "user": STRANGER}]
    (season_root / "data/issues.json").write_text(json.dumps({e.id: 2}))
    monkeypatch.setattr(daily, "today_pt", lambda: e.date - dt.timedelta(days=2))
    daily.main()
    assert any("In 2 days" in c for c in fake_gh.comments[2] if isinstance(c, str))


def test_a_strangers_issue_is_not_adopted(fake_gh, schedule, season_root, monkeypatch):  # noqa: F811
    monkeypatch.setattr(sync_issues, "today_pt", lambda: D(2026, 10, 1))
    e = schedule[3][0]
    fake_gh.add_issue(9, marker(e.id))["user"] = STRANGER
    sync_issues.main()
    assert json.loads((season_root / "data/issues.json").read_text())[e.id] != 9
    assert fake_gh.issues[9]["title"] == "old"


# ---------------------------------------------------------------- reminders
@pytest.mark.parametrize("days, expect", [(7, "7d"), (6, "7d"), (5, None), (3, None), (2, "2d"), (1, "2d"), (0, "0d")])
def test_a_missed_reminder_goes_out_the_next_day(fake_gh, schedule, season_root, monkeypatch, days, expect):  # noqa: F811
    sched, _, _, events = schedule
    assert sorted(sched["reminder_days_before"]) == [0, 2, 7]
    e = events[1]
    fake_gh.add_issue(2, marker(e.id))
    (season_root / "data/issues.json").write_text(json.dumps({e.id: 2}))
    monkeypatch.setattr(daily, "today_pt", lambda: e.date - dt.timedelta(days=days))
    daily.main(); daily.main()                                             # never twice
    got = [c for c in fake_gh.comments.get(2, []) if "<!-- reminder:" in c]
    assert len(got) == (1 if expect else 0)
    if expect:
        assert f"<!-- reminder:{expect} -->" in got[0]
        assert ("Tomorrow" in got[0]) is (days == 1)


def test_followed_players_get_the_completed_box_once_more(followed_game, monkeypatch):  # noqa: F811
    root, fake, lines = followed_game
    monkeypatch.setattr(daily, "today_pt", lambda: D(2026, 11, 10))
    f = next((root / "data/box").glob("*.json")); full = f.read_text()
    g = json.loads(full); g["lines"] = PARTIAL_BOX(lines); f.write_text(json.dumps(g))
    daily.main(); daily.main()
    f.write_text(full)
    daily.main(); daily.main()
    box = [c for c in fake.comments[7] if "Box score —" in c]
    assert len(box) == 2 and "not entered yet" in box[0] and "not entered yet" not in box[1]


def test_tournament_result_is_posted_again_when_it_grows(fake_gh, schedule, season_root, monkeypatch):  # noqa: F811
    edit_games(season_root, lambda games: [{"date": "2026-12-18", "end_date": "2026-12-20", "opponent": "Delta Tournament",
                                            "site": "neutral", "venue": "neutral", "type": "tournament"}])
    eid = "2026-12-18-delta-tournament"
    fake_gh.add_issue(3, marker(eid))
    (season_root / "data/issues.json").write_text(json.dumps({eid: 3}))
    game = lambda d, o: {"date": d, "opponent": o, "outcome": "W", "us": 70, "them": 60, "score": "70-60", "raw": "W, 70-60", "status": "Final"}
    games = [game("2026-12-18", "A"), game("2026-12-19", "B")]
    monkeypatch.setattr(daily, "today_pt", lambda: D(2026, 12, 21))
    for n in (2, 2, 3, 3):
        (season_root / "data/results.json").write_text(json.dumps({eid: {"games": (games + [game("2026-12-20", "C")])[:n]}}))
        daily.main()
    res = [c for c in fake_gh.comments[3] if "<!-- result -->" in c]
    assert len(res) == 2 and "vs C" in res[1]


# ---------------------------------------------------------------- results
def test_tournament_keeps_days_the_source_dropped(season_root, offline_sources, monkeypatch):
    edit_games(season_root, lambda g: as_tournament(g, "2025-11-13", "2025-11-16", "ARC Tournament"))
    fetch_results.main()
    (eid, before), = [(k, v["games"]) for k, v in results_json(season_root).items() if "games" in v]
    assert len(before) >= 2
    only = before[0]
    monkeypatch.setattr(fetch_results, "get_rows", lambda sched: ([
        {"date": D.fromisoformat(only["date"]), "opponent": only["opponent"], "raw": only["raw"], "status": "Final"}], "short"))
    fetch_results.main()
    after = results_json(season_root)[eid]["games"]
    assert [(g["date"], g["score"]) for g in after] == [(g["date"], g["score"]) for g in before]


def test_tonights_score_survives_a_source_that_lags(season_root, offline_sources, monkeypatch):
    fetch_results.main()
    before = results_json(season_root)
    day = max(k[:10] for k in before)
    monkeypatch.setattr(fetch_results, "today_pt", lambda: D.fromisoformat(day))
    monkeypatch.setattr(fetch_results, "get_rows", lambda sched: ([
        {"date": D(2025, 11, 4), "opponent": "De Anza", "raw": "L, 102-78", "status": "Final"}], "behind"))
    fetch_results.main()
    assert set(results_json(season_root)) == set(before)


# ---------------------------------------------------------------- drift
def test_cancelled_game_we_already_removed_is_settled():
    off = fd("2026-12-02", "Coalinga", "18:00", status="CANCELLED")
    assert drift([ev("2026-12-02", "Coalinga", "18:00")], [off])[0].startswith("❌")
    assert drift([], [off]) == []


def test_a_rescheduled_game_is_not_postponed():
    (row,) = parse_feed(cal(vevent("20270112T030000Z", "(Men's Basketball) Cuesta at Ventura",
                                   "Men's Basketball: Cuesta at Ventura\\, Originally postponed from Jan 9")))
    assert row["status"] == "CONFIRMED"


def test_empty_feed_does_not_report_the_whole_season(season_root, monkeypatch, capsys):
    monkeypatch.setattr(check_feed, "fetch_feed", lambda url: cal())
    monkeypatch.setattr(check_feed, "today_pt", lambda: D(2025, 11, 1))
    assert check_feed.main() == 0
    out = capsys.readouterr().out
    assert "lists no games" in out and "Missing from feed" not in out


# ---------------------------------------------------------------- box scores
def test_uncredited_point_is_accepted_once_the_book_is_settled():
    r = Ev({"outcome": "W", "us": 72})
    assert fetch_stats.box_is_complete([{"pts": 71}], r)[0] is False
    assert fetch_stats.box_is_complete([{"pts": 71}], r, settled=True)[0] is True
    assert fetch_stats.box_is_complete([{"pts": 39}], r, settled=True)[0] is False      # half-entered
    assert fetch_stats.box_is_complete([{"pts": 0}], Ev({"outcome": "L", "us": 2}), settled=True)[0] is False


def test_old_box_file_of_a_renamed_game_is_not_counted(stats_env):  # noqa: F811
    root, e, _, _ = stats_env
    fetch_stats.run(None)
    f = root / "data/box" / f"{e.id}.json"
    (root / "data/box/2025-11-04-old-name.json").write_text(f.read_text())
    fetch_stats.run(None)
    assert len(json.loads((root / "data/stats.json").read_text())["games"]) == 1


def test_a_multi_day_event_does_not_take_one_games_box(stats_env, monkeypatch):  # noqa: F811
    root, e, _, _ = stats_env
    edit_games(root, lambda games: [{"date": e.date.isoformat(), "end_date": (e.date + dt.timedelta(days=1)).isoformat(),
                                     "opponent": f"{e.opponent} Tournament", "site": "neutral", "venue": "neutral", "type": "tournament"}])
    monkeypatch.setattr(fetch_stats, "today_pt", lambda: e.date + dt.timedelta(days=3))
    fetch_stats.run(None)
    assert not list((root / "data/box").glob("*.json"))


# ---------------------------------------------------------------- issues and the Pi
def test_game_put_back_on_the_schedule_reopens_its_issue(fake_gh, schedule, monkeypatch):  # noqa: F811
    monkeypatch.setattr(sync_issues, "today_pt", lambda: D(2026, 10, 1))
    e = schedule[3][1]
    fake_gh.add_issue(4, marker(e.id), state="closed")
    sync_issues.main()
    assert fake_gh.issues[4]["state"] == "open"


def test_finished_game_stays_closed(fake_gh, schedule, monkeypatch):  # noqa: F811
    e = schedule[3][1]
    monkeypatch.setattr(sync_issues, "today_pt", lambda: e.end_date)       # closed tonight, right after the final
    fake_gh.add_issue(4, marker(e.id), state="closed")
    sync_issues.main()
    assert fake_gh.issues[4]["state"] == "closed"


def test_pi_job_never_publishes_a_half_merged_file(repos):  # noqa: F811
    a, b, origin = repos
    stats = "data/teams/mbb/stats.json"
    (b / stats).write_text("from b\n"); sh(b, "git", "commit", "-qam", "b"); sh(b, "git", "push", "-q")
    (a / stats).write_text("interrupted\n")                                # left by a run that was cut off
    sh(a, "sh", "scripts/pi_stats_job.sh")
    assert sh(origin, "git", "show", f"main:{stats}").stdout == "from b\n" == (a / stats).read_text()
    (b / stats).write_text("b2\n"); sh(b, "git", "commit", "-qam", "b2"); sh(b, "git", "push", "-q")
    (a / stats).write_text("a2\n"); sh(a, "git", "commit", "-qam", "conflicting, never pushed")
    for _ in range(2):                                                     # and it keeps working afterwards
        assert "no change" in sh(a, "sh", "scripts/pi_stats_job.sh").stdout
    assert (a / stats).read_text() == "b2\n"


def test_links_do_not_flip_when_the_team_site_is_unreachable(season_root, offline_sources, monkeypatch):
    """Team site up: direct links. Next run it is blocked: the league's short links must not replace them."""
    import fetch_results
    import json
    out = season_root / "data/results.json"
    fetch_results.run(None); first = out.read_text()
    assert "cuestaathletics.com" in first

    def blocked(url, must_contain="event-row"):
        raise RuntimeError("blocked")
    monkeypatch.setattr(fetch_results, "fetch", blocked)
    fetch_results.run(None)
    assert out.read_text() == first
    wrong = json.loads(first)                                     # a corrected score does not keep the old links
    eid = next(k for k, r in wrong.items() if "cuestaathletics.com" in r.get("boxscore", ""))
    wrong[eid]["us"] += 1; out.write_text(json.dumps(wrong))
    fetch_results.run(None)
    assert "cuestaathletics.com" not in json.loads(out.read_text())[eid].get("boxscore", "")
