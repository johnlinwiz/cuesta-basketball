#!/usr/bin/env python3
"""Is now a game window? Decides whether a frequent (every-15-min) workflow run should do work.

A window opens WINDOW_BEFORE before tip-off and closes WINDOW_AFTER after the game's expected
end (default length + overtime slack), so finals posted late in the evening are still caught.
All-day events (tournaments with no time yet) count as 10:00–23:59 Pacific on each day.

    python3 scripts/gameday.py                 # prints active=true|false (+ why)
    GITHUB_OUTPUT=... python3 scripts/gameday.py --gha

Runs that aren't the frequent schedule (push, manual, the two morning crons) are always active:
set EVENT_NAME / EVENT_SCHEDULE (from github.event_name / github.event.schedule).

Catch-up: every run that got everything done (issues synced, reminders posted, site built) ends with
`gameday.py --done`, which records the date and a hash of the inputs in data/last_run.json. A frequent
run is also active when
  * no run has finished today (from CATCH_UP_AFTER on): GitHub sometimes skips the morning crons, and a
    run can fail half-way;
  * the inputs changed since: GitHub drops a waiting push run when a newer run queues up behind it.
"""
import datetime as dt
import hashlib
import json
import os
import sys

import common
from common import TZ, load, teams

WINDOW_BEFORE = dt.timedelta(hours=1)
WINDOW_AFTER = dt.timedelta(hours=6)
FULL_RUN_CRONS = {"17 11 * * *", "47 13 * * *"}     # the daily morning runs in daily.yml
CATCH_UP_AFTER = dt.time(4, 0)                        # Pacific; the first morning cron is ~4:17 AM PDT


def marker():
    return common.ROOT / "data" / "last_run.json"


def inputs_hash():
    """What a person or the Pi pushes: schedules, venues, box scores/rosters, code (not what runs write)."""
    root, h = common.ROOT, hashlib.sha256()
    for pat in ("data/venues.yaml", "data/**/schedule.yaml", "data/**/stats.json", "data/**/box/*.json", "scripts/*.py"):
        for p in sorted(root.glob(pat)):
            h.update(p.relative_to(root).as_posix().encode() + b"\0" + p.read_bytes())
    return h.hexdigest()


def last_run():
    """{"date": ..., "inputs": ...} of the last complete run ({} if unknown)."""
    try:
        return json.loads(marker().read_text())
    except (OSError, ValueError):
        return {}


def windows(events):
    for e in events:
        if e.all_day:
            d = e.date
            while d <= e.end_date:
                yield (e, dt.datetime.combine(d, dt.time(10, 0), TZ), dt.datetime.combine(d, dt.time(23, 59), TZ))
                d += dt.timedelta(days=1)
        else:
            yield (e, e.start - WINDOW_BEFORE, e.end + WINDOW_AFTER)


def active_game(now, all_events):
    """The first event whose window contains `now`, else None."""
    for e, start, end in windows(all_events):
        if start <= now <= end:
            return e
    return None


def decide(now=None, event_name=None, schedule=None):
    event_name = event_name if event_name is not None else os.environ.get("EVENT_NAME", "")
    schedule = schedule if schedule is not None else os.environ.get("EVENT_SCHEDULE", "")
    if event_name != "schedule" or schedule in FULL_RUN_CRONS:
        return True, f"full run ({event_name or 'local'}{' ' + schedule if schedule else ''})"
    now = now or dt.datetime.now(TZ)
    last = last_run()
    if last:
        if last.get("date", "") < now.date().isoformat() and now.time() >= CATCH_UP_AFTER:
            return True, f"catch-up: no complete run yet today (last {last.get('date')})"
        if last.get("inputs") != inputs_hash():
            return True, "catch-up: schedules, stats or code changed since the last complete run"
    events = [e for key in teams() for e in load(key)[3]]
    e = active_game(now, events)
    if e:
        return True, f"game window: {e.team_short} {e.title()}"
    return False, f"no game window at {now:%a %b %-d %-I:%M %p} PT"


def main(argv):
    if "--done" in argv:
        marker().write_text(json.dumps({"date": dt.datetime.now(TZ).date().isoformat(), "inputs": inputs_hash()}) + "\n")
        return 0
    active, why = decide()
    print(f"active={'true' if active else 'false'}  # {why}")
    if "--gha" in argv and os.environ.get("GITHUB_OUTPUT"):
        with open(os.environ["GITHUB_OUTPUT"], "a") as f:
            f.write(f"active={'true' if active else 'false'}\n")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
