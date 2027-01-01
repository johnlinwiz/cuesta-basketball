"""Thin wrapper over the `gh` CLI (uses GH_TOKEN / GITHUB_TOKEN from the environment)."""
import json
import subprocess

from common import REPO


TRUSTED = {"github-actions[bot]", REPO.split("/")[0]}


def ours(item):
    """Was this issue/comment written by the bot or the repo owner? The hidden markers that control reminders
    only count there: anyone can comment on (or open) an issue in a public repo."""
    return (item.get("user") or {}).get("login") in TRUSTED


def api(path, method="GET", fields=None, paginate=False):
    """paginate=True follows every page of a list and returns one flat list."""
    cmd = ["gh", "api", "-X", method, "-H", "Accept: application/vnd.github+json"]
    cmd.append(path if path.startswith("/") else f"/repos/{REPO}/{path}")
    if paginate:
        cmd += ["--paginate", "--slurp"]              # -> [[page 1...], [page 2...]]
    payload = None
    if fields is not None:
        cmd += ["--input", "-"]
        payload = json.dumps(fields)
    r = subprocess.run(cmd, input=payload, capture_output=True, text=True)
    if r.returncode != 0:
        raise RuntimeError(f"gh api {method} {path} failed: {r.stderr.strip() or r.stdout.strip()}")
    out = r.stdout.strip()
    if not out:
        return [] if paginate else None
    data = json.loads(out)
    return [x for page in data for x in page] if paginate else data
