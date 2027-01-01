"""Line coverage of the page's own script, from Chromium's built-in profiler (JS_COVERAGE=<dir> turns it on).

Each page drops one JSON of executed characters; report() merges them and prints covered / missed lines.
"""
import json
import pathlib
import sys
import uuid

MARK = "renderSeasonTable"      # identifies our script among the page's


def units(s):
    """Length the way the browser counts it: an emoji is two UTF-16 units."""
    return len(s.encode("utf-16-le")) // 2


def start(page):
    c = page.context.new_cdp_session(page)
    c.send("Profiler.enable"); c.send("Debugger.enable")
    c.send("Profiler.startPreciseCoverage", {"callCount": True, "detailed": True})
    return c


def stop(cdp, outdir):
    for s in cdp.send("Profiler.takePreciseCoverage")["result"]:
        if not any(f["functionName"] == MARK for f in s["functions"]):
            continue
        src = cdp.send("Debugger.getScriptSource", {"scriptId": s["scriptId"]})["scriptSource"]
        ran = bytearray(units(src))
        # outer ranges first, so inner (more exact) blocks overwrite them
        for r in sorted((r for f in s["functions"] for r in f["ranges"]), key=lambda r: (r["startOffset"], -r["endOffset"])):
            ran[r["startOffset"]:r["endOffset"]] = (b"\1" if r["count"] else b"\0") * (r["endOffset"] - r["startOffset"])
        (pathlib.Path(outdir) / f"{uuid.uuid4().hex}.json").write_text(json.dumps({"src": src, "ran": ran.hex()}))


def report(outdir, floor=0):
    files = [json.loads(p.read_text()) for p in pathlib.Path(outdir).glob("*.json")]
    src = files[0]["src"]
    ran = [0] * units(src)
    for f in files:
        if f["src"] == src:
            for i, b in enumerate(bytes.fromhex(f["ran"])):
                ran[i] |= b
    pos = total = hit = 0; missed = []
    for n, line in enumerate(src.split("\n"), 1):
        code = [pos + units(line[:i]) for i, ch in enumerate(line) if not ch.isspace()]
        pos += units(line) + 1
        t = line.strip()
        if not code or t.startswith("//") or not t.strip("{}()[];,`"):
            continue
        total += 1
        if any(ran[i] for i in code):
            hit += 1
        else:
            missed.append((n, t[:110]))
    pct = 100 * hit / total
    print(f"docs/index.html script: {hit}/{total} lines = {pct:.1f}%")
    for n, t in missed:
        print(f"  missed {n}: {t}")
    return 0 if pct >= floor else 1


if __name__ == "__main__":
    sys.exit(report(sys.argv[1], float(sys.argv[2]) if len(sys.argv) > 2 else 0))
