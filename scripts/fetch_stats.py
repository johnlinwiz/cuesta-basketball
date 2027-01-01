#!/usr/bin/env python3
"""Player stats from the official box scores + roster (PrestoSports).

    python3 scripts/fetch_stats.py              # every team; polite: only fetches what's missing
    python3 scripts/fetch_stats.py --force      # re-read roster and every box score

GitHub's runners get HTTP 405 from these pages, so this runs from a home connection (the Pi4 cron
job, scripts/pi_stats_job.sh). Writes per team:
  data/teams/<t>/box/<event-id>.json   one parsed box score per finished game (never refetched)
  data/teams/<t>/stats.json            roster + per-game lines + season totals (scrimmages excluded)
"""
import datetime as dt
import html
import json
import re
import subprocess
import sys
import time

from check_feed import norm
import common
from common import TZ, load, team_file, teams, today_pt
from fetch_results import parse_page

BROWSER_UA = ("Mozilla/5.0 (Macintosh; Intel Mac OS X 14_0) AppleWebKit/537.36 (KHTML, like Gecko) "
              "Chrome/141 Safari/537.36")
COLS = ["min", "fg", "fg3", "ft", "oreb", "dreb", "reb", "ast", "stl", "blk", "to", "pf", "pts"]
SPLIT = {"fg": ("fgm", "fga"), "fg3": ("fg3m", "fg3a"), "ft": ("ftm", "fta")}
TOTALS = ["min", "fgm", "fga", "fg3m", "fg3a", "ftm", "fta", "oreb", "dreb", "reb", "ast", "stl", "blk", "to", "pf", "pts"]
ROSTER_MAX_AGE = dt.timedelta(hours=24)
MIN_ROSTER = 5
SETTLED_DAYS = dt.timedelta(days=3)
SCRIMMAGE_RETRY_DAYS = dt.timedelta(days=7)   # rarely scored: don't keep asking
RETRY_DAYS = dt.timedelta(days=21)      # tournament hosts can take weeks to enter a box score (Dec 2026)


def text(fragment):
    return re.sub(r"\s+", " ", html.unescape(re.sub(r"<[^>]+>", " ", fragment))).strip()


# Since ~2026-12-07 cuestaathletics.com (and cccaasports.org) answer plain HTTP clients with an empty
# "202" bot check; a real browser passes it. So: curl first (fast, nothing to install), and on a block
# fall back to headless Chromium via Playwright - one browser per run, so the check is passed once.
BLOCKED = {"202", "403", "405", "429"}
_browser = {}


def curl(url):
    r = subprocess.run(["curl", "-sL", "--max-time", "60", "-A", BROWSER_UA, "-w", "\n%{http_code}", url],
                       capture_output=True, text=True)
    body, _, code = r.stdout.rpartition("\n")
    return code, body


def browser_fetch(url):
    from playwright.sync_api import sync_playwright   # optional dependency (requirements-dev.txt)
    if not _browser:
        import atexit
        _browser["pw"] = sync_playwright().start()
        _browser["b"] = _browser["pw"].chromium.launch()
        _browser["ctx"] = _browser["b"].new_context(user_agent=BROWSER_UA, locale="en-US")
        atexit.register(lambda: (_browser["b"].close(), _browser["pw"].stop()))
    page = _browser["ctx"].new_page()
    try:
        page.goto(url, wait_until="domcontentloaded", timeout=60000)
        # the bot check reloads into the real page: wait until there is real content
        page.wait_for_function("document.body && document.body.innerText.length > 500", timeout=45000)
        return page.content()
    finally:
        page.close()


def fetch(url):
    code, body = curl(url)
    if code == "200":
        return body
    if code in BLOCKED:
        try:
            return browser_fetch(url)
        except ImportError:
            raise RuntimeError(f"{url} -> HTTP {code} (bot check; install playwright + chromium to get past it)")
        except Exception as err:
            raise RuntimeError(f"{url} -> HTTP {code}, browser fallback failed: {err}")
    raise RuntimeError(f"{url} -> HTTP {code or '?'}")


def num(s):
    s = (s or "").strip()
    return int(s) if re.fullmatch(r"-?\d+", s) else 0


def parse_box(page, team_name="Cuesta"):
    """The full-game player table for `team_name` (first <table> captioned with it)."""
    for m in re.finditer(r"<table\b.*?</table>", page, re.S):
        tb = m.group(0)
        cap = re.search(r"<caption[^>]*>(.*?)</caption>", tb, re.S)
        if not cap or text(cap.group(1)) != team_name:
            continue
        lines, starter = [], True
        for tr in re.findall(r"<tr\b[^>]*>(.*?)</tr>", tb, re.S):
            label = text(tr)
            if label.upper().startswith("RESERVES"):
                starter = False; continue
            name = re.search(r'class="player-name"[^>]*>(.*?)</a>', tr, re.S)
            if not name:
                continue
            pid = re.search(r"players\?id=([a-z0-9]+)", tr)
            no = re.search(r'<span class="uniform">\s*(\d+)', tr)
            cells = [text(c) for c in re.findall(r"<td\b[^>]*>(.*?)</td>", tr, re.S)]
            if len(cells) < len(COLS):
                continue
            line = {"name": text(name.group(1)), "id": pid.group(1) if pid else None,
                    "no": no.group(1) if no else "", "starter": starter}
            for col, raw in zip(COLS, cells):
                if col in SPLIT:
                    made, _, att = raw.partition("-")
                    line[SPLIT[col][0]], line[SPLIT[col][1]] = num(made), num(att)
                else:
                    line[col] = num(raw)
            lines.append(line)
        if lines:
            return lines
    return []


def parse_roster(page):
    """Roster rows: number, name, position, class, height, hometown."""
    out = []
    for tr in re.findall(r"<tr\b[^>]*>(.*?)</tr>", page, re.S):
        cells = [text(c) for c in re.findall(r"<t[dh]\b[^>]*>(.*?)</t[dh]>", tr, re.S)]
        name = re.search(r'<a [^>]*href="[^"]*/(?:bios|players)/[^"]*"[^>]*>(.*?)</a>', tr, re.S)   # Presto: /bios/<slug>
        if not name or len(cells) < 4:
            continue
        def field(label):
            for c in cells:
                if c.startswith(label + ":"):
                    return c.split(":", 1)[1].strip()
            return ""
        no = field("No.") or (cells[0] if re.fullmatch(r"\d+", cells[0]) else "")
        out.append({"no": no, "name": text(name.group(1)), "pos": field("Pos."), "cl": field("Cl."),
                    "ht": field("Ht."), "home": field("Hometown/High School")})
    seen, uniq = set(), []
    for p in out:
        if p["name"] not in seen:
            seen.add(p["name"]); uniq.append(p)
    return uniq


def box_is_complete(lines, e, over=True, settled=False):
    """Only cache a box score once it is final: players' points must add up to Cuesta's score.

    Presto sometimes publishes a box score before the stats are entered (all zeros, or template
    placeholders); caching that would freeze wrong numbers, since complete box scores aren't refetched.
    With no final score recorded yet, a box is only trusted once the game day is over (`over`): during the
    game Presto serves a live box that looks complete.
    """
    if not lines:
        return False, "no Cuesta player table"
    pts = sum(l.get("pts", 0) for l in lines)
    us = (e.result or {}).get("us") if e.result and "outcome" in e.result else None
    if us is not None and not (e.result or {}).get("forfeit"):
        # days later a point or two that no player got credit for is how the book stands, not work in progress
        return (pts == us or (settled and 0 < pts and abs(pts - us) <= 3), f"player points {pts} vs final score {us}")
    if not over:
        return False, f"player points {pts}, no final score yet"
    return (pts > 0, f"player points {pts}")


def normalize_game(g):
    """Presto writes MIN 1 for every player when the stat crew didn't track minutes (the points and
    shooting are still right). Mark those minutes unknown (None) instead of 1, so per-game minutes
    aren't dragged down; such box scores list only the players who appeared."""
    if "minutes" in g and "partial" in g:              # already normalized
        return g
    lines = g["lines"]
    known = g["minutes"] if "minutes" in g else not (lines and all(l.get("min", 0) <= 1 for l in lines))
    if not known:
        lines = [{**l, "min": None} for l in lines]
    return {**g, "lines": lines, "minutes": known, "partial": is_partial(lines)}


# Stats the crew sometimes leaves for later: a box score with points but no rebounds or assists at all
# (no real game has none) is "partial" - its points and shooting count, these don't (yet).
PARTIAL_KEYS = ["oreb", "dreb", "reb", "ast", "stl", "blk", "to", "pf"]


def is_partial(lines):
    return any(l.get("pts") for l in lines) and not any((l.get("reb") or 0) + (l.get("ast") or 0) for l in lines)


def appeared(ln):
    return ln.get("min") is None or ln.get("min", 0) > 0


def season_totals(games, exclude):
    """Per player: games played/started, stat totals; `mgp` = games with minutes recorded (MIN/game = min/mgp),
    `sgp` = games with full stats (REB/AST/... per game = total/sgp; partial box scores don't add to those)."""
    tot = {}
    for g in map(normalize_game, games):
        if g["event"] in exclude:
            continue
        for ln in g["lines"]:
            key = ln.get("id") or ln["name"]
            t = tot.setdefault(key, {"name": ln["name"], "no": ln.get("no", ""), "gp": 0, "gs": 0, "mgp": 0, "sgp": 0, **{k: 0 for k in TOTALS}})
            if appeared(ln):
                t["gp"] += 1
                t["gs"] += 1 if ln.get("starter") else 0
                t["mgp"] += 1 if ln.get("min") is not None else 0
                t["sgp"] += 0 if g["partial"] else 1
            for k in TOTALS:
                if not (g["partial"] and k in PARTIAL_KEYS):
                    t[k] += ln.get(k) or 0
    return sorted(tot.values(), key=lambda t: (-t["pts"], t["name"]))


def roster_stamp(team):
    """When the roster was last read: kept in .cache/ (git-ignored), so a daily re-check that finds
    nothing new doesn't produce a commit."""
    return common.ROOT / ".cache" / f"roster-{team or 'team'}.txt"


def run(team, force=False):
    sched, _, _, events = load(team)
    stats_path = team_file(team, "stats.json")
    box_dir = team_file(team, "box"); box_dir.mkdir(exist_ok=True)
    on_disk = stats_path.read_text() if stats_path.exists() else ""
    prev = json.loads(on_disk) if on_disk else {}
    today = today_pt()
    # (A multi-day event has no box score of its own: "Redwoods Tournament" must not grab the day-1 Redwoods game.)
    finished = [e for e in events if e.end_date <= today and e.end_date == e.date]
    settled = lambda e: today - e.end_date >= SETTLED_DAYS
    # Fetched until complete: missing, saved without minutes, or partial (points only - the stat crew often
    # finishes the box later: rebounds, assists, minutes). Left alone RETRY_DAYS after the game (--force re-reads).
    def retrying(e):
        if (e.result or {}).get("forfeit"):
            return False                              # not played: there will never be a box score
        return e.end_date >= today - (SCRIMMAGE_RETRY_DAYS if e.type == "scrimmage" else RETRY_DAYS)
    def provisional(e):
        f = box_dir / f"{e.id}.json"
        if not f.exists():
            return True
        g = normalize_game(json.loads(f.read_text()))
        return not g["minutes"] or g["partial"] or not box_is_complete(g["lines"], e, settled=settled(e))[0]   # or the final disagrees
    missing = [e for e in finished if force or (retrying(e) and provisional(e))]
    stamp = roster_stamp(team)
    roster_age = dt.datetime.now(TZ) - dt.datetime.fromisoformat(stamp.read_text().strip()) if stamp.exists() else None
    need_roster = force or not prev.get("roster") or roster_age is None or roster_age > ROSTER_MAX_AGE

    if missing or need_roster:
        page = fetch(sched["source_url"])           # one request maps every game to its box score
        aliases = {k.lower(): v.lower() for k, v in (sched.get("feed_aliases") or {}).items()}
        box_of = {(r["date"], norm(r["opponent"], aliases)): r.get("boxscore") for r in parse_page(page, sched["source_url"])}
        for e in missing:
            url = box_of.get((e.date, norm(e.opponent, aliases)))
            if not url:
                continue                              # scrimmage / not posted yet: try again next run
            try:
                lines = parse_box(fetch(url))
            except Exception as err:                  # one bad page never blocks the other games or the roster
                print(f"::warning::{team}: box score {e.id} skipped: {err}")
                continue
            ok, why = box_is_complete(lines, e, over=e.end_date < today, settled=settled(e))
            if not ok:
                print(f"{team}: box score {e.id} not final yet ({why}); will retry")
                continue
            f = box_dir / f"{e.id}.json"
            new = json.dumps({"event": e.id, "date": e.date.isoformat(), "opponent": e.opponent, "boxscore": url,
                              "lines": lines}, indent=1) + "\n"
            if not f.exists() or f.read_text() != new:
                print(f"{team}: box score {e.id} ({len(lines)} players){' updated' if f.exists() else ''}")
                f.write_text(new)
            time.sleep(1)                             # polite to the athletics site
        if need_roster:
            roster_url = re.sub(r"/schedule.*$", "/roster", sched["source_url"])
            try:
                roster = parse_roster(fetch(roster_url))
                if len(roster) < MIN_ROSTER:          # changed markup or an error page: keep the saved roster
                    raise RuntimeError(f"only {len(roster)} players found")
                prev["roster"] = roster
                stamp.parent.mkdir(exist_ok=True)
                stamp.write_text(dt.datetime.now(TZ).isoformat(timespec="seconds") + "\n")
                print(f"{team}: roster {len(roster)} players")
            except Exception as err:
                print(f"::warning::{team} roster skipped: {err}")

    current = {e.id for e in events}                  # a renamed/moved game's old file would count it twice
    games = sorted((normalize_game(json.loads(p.read_text())) for p in box_dir.glob("*.json")
                    if p.stem in current), key=lambda g: g["date"])
    exclude = {e.id for e in events if e.type == "scrimmage"}
    out = {"roster": prev.get("roster", []), "games": games, "season": season_totals(games, exclude)}
    new = json.dumps(out, indent=1) + "\n"
    if new != on_disk:                                # compare with the file, not the (mutated) dict
        stats_path.write_text(new)
    print(f"{team}: {len(games)} box scores, {len(out['season'])} players")


def main(argv):
    for key in teams():
        try:
            run(key, force="--force" in argv)
        except Exception as err:                      # one team failing never blocks the other
            print(f"::warning::{key} stats skipped: {err}")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
