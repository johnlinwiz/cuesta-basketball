"""Failure handling: bad sources, interrupted pushes and unreadable issues must not lose data or block the rest."""
import datetime as dt
import json
import os
import pathlib
import subprocess

import pytest
import yaml

import common
import daily
import fetch_results
import fetch_stats
import gh
import sync_issues
from fetch_results import feed_rows
from test_drift import ev, fd, run as drift
from test_feed import cal, vevent
from test_issues import FakeGitHub, fake_gh, marker, schedule  # noqa: F401 (fixtures)
from test_results import results_json
from test_stats import Ev, page, stats_env  # noqa: F401 (fixture)

REPO = pathlib.Path(__file__).resolve().parents[2]
D = dt.date


# ---------------------------------------------------------------- scores
@pytest.mark.parametrize("desc, counted", [
    ("Men's Basketball: Oxnard at Cuesta (30-41)\\, Final\\, 30-41", True),
    ("Men's Basketball: Oxnard at Cuesta (30-41)\\, Final - OT\\, 30-41", True),
    ("Men's Basketball: Oxnard at Cuesta (0-2)\\, FinalForfeit Away\\, 0-2", True),
    ("Men's Basketball: Oxnard at Cuesta (30-41)\\, 2nd Half\\, 30-41", False),             # in progress
    ("Men's Basketball: Oxnard at Cuesta (30-41)\\, Classic - Consolation Final\\, 30-41", False),   # event name only
    ("Men's Basketball: Oxnard at Cuesta (0-2)\\, Cancelled\\, 0-2", False),
])
def test_only_final_scores_count(monkeypatch, desc, counted):
    score = desc.split("(")[1].split(")")[0]
    text = cal(vevent("20270211T030000Z", f"(Men's Basketball) Oxnard at Cuesta ({score})", desc))
    monkeypatch.setattr(fetch_results, "fetch_feed", lambda url: text)
    assert len(feed_rows({"feed_url": "https://x.example/f"})) == int(counted)


def test_empty_feed_does_not_erase_scores(season_root, offline_sources, monkeypatch):
    fetch_results.main()
    before = results_json(season_root)
    assert len(before) > 20
    monkeypatch.setattr(fetch_results, "fetch_feed", lambda url: cal())
    monkeypatch.setattr(fetch_results, "fetch", lambda *a, **k: (_ for _ in ()).throw(RuntimeError("HTTP 405")))
    fetch_results.main()
    assert results_json(season_root) == before


def test_short_feed_keeps_scores_of_past_games(season_root, offline_sources, monkeypatch, capsys):
    fetch_results.main()
    before = results_json(season_root)
    monkeypatch.setattr(fetch_results, "get_rows", lambda sched: ([
        {"date": D(2025, 11, 4), "opponent": "De Anza", "raw": "L, 102-78", "status": "Final"}], "short"))
    fetch_results.main()
    assert set(results_json(season_root)) == set(before)
    assert "keeping the recorded one" in capsys.readouterr().out


# ---------------------------------------------------------------- drift
def test_tournament_in_progress_is_not_missing():
    events = [ev("2026-12-17", "Delta Tournament", end_date="2026-12-19", site="neutral", type="tournament")]
    days = [fd(f"2026-12-{d}", "Delta Tournament") for d in (17, 18, 19)]
    for today in (D(2026, 12, 17), D(2026, 12, 18), D(2026, 12, 19)):
        assert drift(events, days, today=today) == []
    assert drift(events, [], today=D(2026, 12, 18))[0].startswith("➖")      # really gone: still reported


# ---------------------------------------------------------------- box scores and roster
def test_live_box_is_not_saved_as_final(stats_env, monkeypatch):
    root, e, _, _ = stats_env
    (root / "data/results.json").write_text("{}")
    f = root / "data/box" / f"{e.id}.json"
    monkeypatch.setattr(fetch_stats, "today_pt", lambda: e.end_date)
    fetch_stats.run(None)
    assert not f.exists()                                                  # game day, no final yet
    monkeypatch.setattr(fetch_stats, "today_pt", lambda: e.end_date + dt.timedelta(days=1))
    fetch_stats.run(None)
    assert f.exists()


def test_saved_box_that_disagrees_with_the_final_is_read_again(stats_env):
    root, e, fetched, _ = stats_env
    fetch_stats.run(None)                                                  # saved: 93 points
    n = len(fetched)
    (root / "data/results.json").write_text(json.dumps({e.id: {"outcome": "W", "us": 99, "them": 40}}))
    fetch_stats.run(None)
    assert any("box.example" in u for u in fetched[n:])


def test_one_bad_box_page_does_not_block_the_rest(stats_env, monkeypatch, capsys):
    root, e, _, _ = stats_env
    ok = fetch_stats.fetch
    monkeypatch.setattr(fetch_stats, "fetch", lambda u: (_ for _ in ()).throw(RuntimeError("HTTP 404")) if "box.example" in u else ok(u))
    fetch_stats.run(None)
    assert "::warning::" in capsys.readouterr().out
    assert len(json.loads((root / "data/stats.json").read_text())["roster"]) >= 12


def test_unreadable_roster_keeps_the_saved_one(stats_env, monkeypatch):
    root, _, _, _ = stats_env
    (root / "data/stats.json").write_text(json.dumps({"roster": [{"name": "Saved Player"}]}))
    ok = fetch_stats.fetch
    monkeypatch.setattr(fetch_stats, "fetch", lambda u: "<html>oops</html>" if u.endswith("/roster") else ok(u))
    fetch_stats.run(None)
    assert json.loads((root / "data/stats.json").read_text())["roster"] == [{"name": "Saved Player"}]
    assert not fetch_stats.roster_stamp(None).exists()                     # so the next run tries again


# ---------------------------------------------------------------- GitHub issues
def test_lists_follow_every_page(monkeypatch):
    calls = []

    def fake_run(cmd, **k):
        calls.append(cmd)
        return subprocess.CompletedProcess(cmd, 0, json.dumps([[{"number": 1}], [{"number": 2}]]), "")
    monkeypatch.setattr(gh.subprocess, "run", fake_run)
    assert gh.api("issues?per_page=100", paginate=True) == [{"number": 1}, {"number": 2}]
    assert "--paginate" in calls[0] and "--slurp" in calls[0]


@pytest.mark.parametrize("error, exit_code", [("gh: Not Found (HTTP 404)", 0), ("gh: Server Error (HTTP 502)", 1)])
def test_one_unreadable_issue_does_not_stop_the_others(fake_gh, schedule, season_root, monkeypatch, error, exit_code):  # noqa: F811
    _, _, _, events = schedule
    bad, good = events[0], events[1]
    fake_gh.add_issue(2, marker(good.id))
    (season_root / "data/issues.json").write_text(json.dumps({bad.id: 1, good.id: 2}))
    (season_root / "data/results.json").write_text("{}")

    def api(path, *a, **k):
        if path.startswith("issues/1"):
            raise RuntimeError(error)
        return fake_gh.api(path, *a, **k)
    monkeypatch.setattr(gh, "api", api)
    monkeypatch.setattr(daily, "today_pt", lambda: good.end_date + dt.timedelta(days=1))
    assert daily.main() == exit_code
    assert fake_gh.issues[2]["state"] == "closed"


def test_second_sync_changes_nothing(fake_gh, schedule, monkeypatch):  # noqa: F811
    """The sync runs on every active job, so it must not rewrite issues that are already right."""
    monkeypatch.setattr(sync_issues, "today_pt", lambda: D(2026, 10, 1))
    sync_issues.main(); sync_issues.main()                                 # create, then fill in (the fake drops labels)
    for iss in fake_gh.issues.values():                                    # GitHub's shape for labels / milestone
        iss["labels"] = [{"name": l} for l in iss["labels"]] + [{"name": "added-by-hand"}]
        iss["milestone"] = {"number": iss["milestone"]}
    fake_gh.calls.clear()
    sync_issues.main()
    assert [c[:2] for c in fake_gh.calls if c[0] != "GET"] == []


# ---------------------------------------------------------------- pushes (real git, throwaway repos)
ENV = {**os.environ, "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@example.com", "GIT_COMMITTER_NAME": "t",
       "GIT_COMMITTER_EMAIL": "t@example.com", "GIT_CONFIG_GLOBAL": "/dev/null", "GIT_CONFIG_NOSYSTEM": "1"}


def sh(cwd, *cmd, check=True, **env):
    r = subprocess.run(cmd, cwd=cwd, capture_output=True, text=True, env={**ENV, **env})
    assert not check or r.returncode == 0, r.stdout + r.stderr
    return r


@pytest.fixture
def repos(tmp_path):
    """origin (bare) + two clones, with stub scripts in place of the real fetch/build."""
    a, b, origin = tmp_path / "a", tmp_path / "b", tmp_path / "origin.git"
    sh(tmp_path, "git", "init", "-q", "--bare", "-b", "main", str(origin))
    sh(tmp_path, "git", "clone", "-q", str(origin), str(a))
    sh(a, "git", "checkout", "-q", "-B", "main")
    for d in ("scripts", "docs", "data/teams/mbb/box", "mbb"):
        (a / d).mkdir(parents=True)
    (a / "scripts/pi_stats_job.sh").write_text((REPO / "scripts/pi_stats_job.sh").read_text())
    (a / "scripts/fetch_stats.py").write_text("")
    (a / "scripts/build.py").write_text("s=open('data/teams/mbb/schedule.yaml').read(); r=open('data/teams/mbb/results.json').read()\n"
                                        "open('docs/site.txt','w').write(s+r)\n")
    for f in ("README.md", "venues.geojson", "docs/site.txt", "mbb/README.md", "data/teams/mbb/schedule.yaml",
              "data/teams/mbb/results.json", "data/teams/mbb/stats.json", "data/teams/mbb/box/x.json"):
        (a / f).write_text("old\n")
    sh(a, "git", "add", "-A"); sh(a, "git", "commit", "-qm", "init"); sh(a, "git", "push", "-q", "-u", "origin", "main")
    sh(tmp_path, "git", "clone", "-q", str(origin), str(b))
    return a, b, origin


def test_pi_job_pushes_a_commit_left_over_from_a_failed_push(repos):
    a, _, origin = repos
    (a / "data/teams/mbb/box/new.json").write_text("{}\n")
    sh(a, "git", "add", "-A"); sh(a, "git", "commit", "-qm", "left over")
    assert "pushed" in sh(a, "sh", "scripts/pi_stats_job.sh").stdout
    assert sh(origin, "git", "log", "-1", "--format=%s", "main").stdout.strip() == "left over"
    assert "no change" in sh(a, "sh", "scripts/pi_stats_job.sh").stdout


def test_workflow_push_survives_a_push_during_the_run(repos):
    """Commit step of daily.yml: the refresh lands on top of the other push and the site is rebuilt from both."""
    steps = yaml.safe_load((REPO / ".github/workflows/daily.yml").read_text())["jobs"]["run"]["steps"]
    script = next(s for s in steps if s.get("name") == "Commit if changed")["run"].replace("python scripts", "python3 scripts") \
        .replace("sleep $((try * 5))", "true")
    a, b, origin = repos
    (b / "data/teams/mbb/schedule.yaml").write_text("new game\n"); (b / "docs/site.txt").write_text("new game\nold\n")
    sh(b, "git", "commit", "-qam", "edit"); sh(b, "git", "push", "-q")
    (a / "data/teams/mbb/results.json").write_text("W 70-60\n"); (a / "docs/site.txt").write_text("old\nW 70-60\n")   # conflicts
    sh(a, "bash", "-e", "-c", script, EVENT_SCHEDULE="")
    show = lambda f: sh(origin, "git", "show", f"main:{f}").stdout
    assert show("data/teams/mbb/schedule.yaml") == "new game\n" and show("data/teams/mbb/results.json") == "W 70-60\n"
    assert show("docs/site.txt") == "new game\nW 70-60\n"
    assert sh(origin, "git", "log", "--format=%s", "main").stdout.split("\n")[:3] == ["chore: daily schedule refresh", "edit", "init"]
