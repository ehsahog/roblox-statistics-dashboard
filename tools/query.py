"""Query Roblox Open Cloud Analytics directly – handy for trying out metrics before adding them to app.py.

The API key is read from ROBLOX_API_KEY or from the file .roblox_api_key in the project root (never printed).
    python -X utf8 tools/query.py UNIVERSE_ID [days] [METRIC ...]
Without metrics a default list is used. Prints one line per series and saves the raw responses to tools/last.json.
"""
import datetime as dt
import json
import os
import pathlib
import sys
import time
import urllib.error
import urllib.request

ROOT = pathlib.Path(__file__).resolve().parents[1]
BASE = "https://apis.roblox.com/analytics-query-api/"
DEFAULT = [
    "UniqueUsersWithImpressions", "ImpressionCVR", "UniqueUsersWithPlaySessions", "QualifiedEndToEndCVR",
    "DailyActiveUsers", "Visits", "AverageSessionLengthMinutes", "AveragePlayTimeMinutesPerDAU",
    "ForwardD1Retention", "DailyRevenue",
]


def api_key():
    k = os.environ.get("ROBLOX_API_KEY", "").strip()
    f = ROOT / ".roblox_api_key"
    if not k and f.exists():
        k = f.read_text(encoding="utf-8").strip()
    if not k:
        sys.exit("Set ROBLOX_API_KEY or put the key in .roblox_api_key")
    return k


def call(url, key, data=None):
    req = urllib.request.Request(url, data=json.dumps(data).encode() if data else None,
                                 method="POST" if data else "GET",
                                 headers={"x-api-key": key, "Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=60) as r:
            return json.loads(r.read() or b"{}")
    except urllib.error.HTTPError as e:
        return {"done": True, "error": {"code": e.code, "message": e.read().decode(errors="replace")[:300]}}


def metric(universe, key, name, start, end, granularity="OneDay"):
    body = {"metric": name, "granularity": granularity,
            "startTime": start.strftime("%Y-%m-%dT00:00:00Z"), "endTime": end.strftime("%Y-%m-%dT00:00:00Z")}
    resp = call(f"{BASE}v1/universes/{universe}/metrics", key, body)
    for _ in range(30):
        if resp.get("done", True):
            return resp
        time.sleep(2)
        resp = call(BASE + resp["path"], key)
    return resp


def main():
    args = sys.argv[1:]
    if not args or not args[0].isdigit():
        sys.exit(__doc__)
    universe = int(args.pop(0))
    days = int(args.pop(0)) if args and args[0].isdigit() else 7
    names = args or DEFAULT
    key = api_key()
    end = dt.datetime.now(dt.timezone.utc).date() + dt.timedelta(days=1)
    start = end - dt.timedelta(days=days)
    out = {}
    for n in names:
        s = metric(universe, key, n, start, end)
        out[n] = s
        if "error" in s:
            print(f"{n}: ERROR {s['error']}")
            continue
        series = s.get("response", {}).get("values", [])
        if not series:
            print(f"{n}: (no data)")
            continue
        for ser in series:
            label = ", ".join(f"{b.get('dimension')}={b.get('value')}" for b in ser.get("breakdowns") or [])
            points = "  ".join(f"{p['time'][5:10]}: {round(p['value'], 3) if isinstance(p.get('value'), (int, float)) else p.get('value')}"
                               for p in ser.get("dataPoints", []))
            print(f"{n}{' [' + label + ']' if label else ''}: {points or '(no points)'}")
    (pathlib.Path(__file__).parent / "last.json").write_text(json.dumps(out, indent=1, ensure_ascii=False), encoding="utf-8")


if __name__ == "__main__":
    main()
