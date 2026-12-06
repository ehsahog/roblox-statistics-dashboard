"""Roblox Statistics Dashboard – analytics for Roblox experiences, in one small Python service.

Experiences and their Open Cloud API keys are added under /admin and stored in SQLite (data/stats.db).
Three background jobs run for every active experience:
  * live  (every LIVE_MIN minutes, default 2): players online, visits, favorites, votes – public games API, no key.
  * hour  (every HOUR_MIN minutes, default 15): Open Cloud Analytics metrics with hourly granularity.
  * day   (every DAY_MIN minutes, default 60): daily metrics. (Roblox daily data lags 1–3 days.)

Web: / dashboard, /admin settings, /api/games, /api/summary, /api/live, /api/metric, /api/unique, /api/funnels, /api/status (all take ?game=).
The dashboard and the read endpoints are public unless "Require login" is switched on under /admin; then they need
the admin session or a read token (Authorization: Bearer …).
Python standard library only.
"""
import hashlib
import hmac
import json
import os
import re
import secrets
import sqlite3
import sys
import threading
import time
import traceback
import urllib.error
import urllib.request
from datetime import datetime, timedelta, timezone
from http.cookies import SimpleCookie
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

DB = Path(os.environ.get("DB_PATH", "data/stats.db"))
PORT = int(os.environ.get("PORT", "8080"))
LIVE_MIN = float(os.environ.get("LIVE_MIN", "2"))
HOUR_MIN = float(os.environ.get("HOUR_MIN", "15"))
DAY_MIN = float(os.environ.get("DAY_MIN", "60"))
DAY_BACK = int(os.environ.get("DAY_BACK", "35"))
STATIC = Path(__file__).parent / "static"
ICONS = {p.name for p in (STATIC / "icons").glob("*.png")}
API = "https://apis.roblox.com/analytics-query-api/"
DEFAULT_PASSWORD = "admin"
SESSION_DAYS = 30
COOKIE = "rsd_session"

# (metric, granularity, breakdown) – breakdown "" = total
DAILY = [
    ("UniqueUsersWithImpressions", "OneDay", ""),
    ("ImpressionCVR", "OneDay", ""),
    ("UniqueUsersWithClicks", "OneDay", ""),
    ("ClickCVR", "OneDay", ""),
    ("UniqueUsersWithPlaySessions", "OneDay", ""),
    ("QualifiedUniqueUsersWithPlaySessions", "OneDay", ""),
    ("QualifiedEndToEndCVR", "OneDay", ""),
    ("DailyActiveUsers", "OneDay", ""),
    ("DailyActiveUsers", "OneDay", "Platform"),
    ("DailyActiveUsers", "OneDay", "IsNewUser"),
    ("DailyActiveUsers", "OneDay", "AgeGroupV2"),
    ("Visits", "OneDay", ""),
    ("AverageSessionLengthMinutes", "OneDay", ""),
    ("AveragePlayTimeMinutesPerDAU", "OneDay", ""),
    ("TotalPlayTimeHours", "OneDay", ""),
    ("ForwardD1Retention", "OneDay", ""),
    ("ForwardD7Retention", "OneDay", ""),
    ("DailyRevenue", "OneDay", ""),
    ("DailyRevenue", "OneDay", "RevenueSource"),
    ("PayingUsers", "OneDay", ""),
    # in-game economy – needs the experience to log AnalyticsService:LogEconomyEvent (see README)
    ("EconomyTransactionAmount", "OneDay", "FlowType,ItemSku"),
    ("EconomyTransactionCount", "OneDay", "FlowType,ItemSku"),
    ("EconomyTransactionAmount", "OneDay", "FlowType,CustomField1"),
    ("EconomyAverageWalletBalance", "OneDay", ""),
    ("ItemMonetizationRevenue", "OneDay", "ProductKey"),
    ("RFYPlayThroughRate", "OneDay", ""),
    ("TotalAbuseReports", "OneDay", ""),
    # players active on 2+ of the last 7 days (Medium/High) within the month ≈ Creator Hub's "highly engaged players"
    ("MonthlyActiveUsers", "OneDay", "UserSegmentationEngagementLevel"),
    # where players come from, and Roblox Ads campaigns (spend in USD, almost real time)
    ("UniqueUsersWithPlaySessions", "OneDay", "AcquisitionSource"),
    ("QualifiedUniqueUsersWithPlaySessions", "OneDay", "AcquisitionSource"),
    ("SponsoredAdsSpendUsd", "OneDay", "CampaignId,AdId"),
    ("SponsoredAdsImpressions", "OneDay", "CampaignId,AdId"),
    ("SponsoredAdsClicks", "OneDay", "CampaignId,AdId"),
    # stability – Roblox only offers these for some experiences (error 2001 otherwise). Hourly crash counts are
    # unreliable (they show ~1 every hour while the day total is far lower), so only daily values are used.
    ("ClientCrashCount", "OneDay", "OperatingSystem"),
    ("ClientCrashRate15m", "OneDay", ""),
    ("ClientCrashRate15m", "OneDay", "OperatingSystem"),
    ("ClientMemoryUsageAvg", "OneDay", "OperatingSystem"),
    ("ServerCrashCount", "OneDay", ""),
]
# Roblox keeps these metrics for 28 days only; asking for more fails the whole query
SHORT_RETENTION = {"ClientCrashCount", "ClientCrashRate15m", "ClientMemoryUsageAvg", "ServerCrashCount"}
HOURLY = [
    ("ThumbnailImpressions", "OneHour", "ThumbnailAsset"),
    ("ThumbnailQualifiedPlays", "OneHour", "ThumbnailAsset"),
    ("ItemMonetizationRevenue", "OneHour", "ProductKey"),
    ("EconomyTransactionAmount", "OneHour", "FlowType"),
]
HOURLY_BACK = 3  # days of hourly data to fetch
# unique players over the period the dashboard shows. They cannot be added up from daily values (a player who comes
# back is counted every day), so the dashboard asks Roblox for one total over the period (granularity "None").
UNIQUE = {"UniqueUsersWithImpressions", "UniqueUsersWithClicks", "UniqueUsersWithPlaySessions",
          "QualifiedUniqueUsersWithPlaySessions", "DailyActiveUsers"}
# (metric, breakdown) pairs the dashboard may ask for. DailyActiveUsers over a period counts each player once, and
# unlike the play-session metrics it can be split by Country.
UNIQUE_DIMS = {"", "AcquisitionSource", "Country"}
# funnels logged with AnalyticsService:LogOnboardingFunnelStepEvent / LogFunnelStepEvent, also asked for per period.
# FunnelName is filter-only, so the names come from the dimension-values endpoint and each funnel is queried on its
# own, broken down by step.
FUNNEL = "FunnelUserTotalCount"
DEFAULT_DAYS = 30  # the dashboard's default period; its totals are fetched ahead with the daily job
RANGE_TTL = 7200  # seconds a period total is kept; daily data keeps arriving for 1–3 days
range_cache = {}  # key -> (fetched, data)
range_lock = threading.Lock()
range_misses = []  # times a period total had to be fetched – limited, as the dashboard needs no login

status = {}  # universe -> {"live", "hour", "day", "errors": {metric: text}}
job_errors = {}
wakers = []
failed_logins = {}  # ip -> timestamps
thumb_cache = {}  # asset id -> (fetched, image url)


def st(u):
    return status.setdefault(u, {"live": None, "hour": None, "day": None, "errors": {}})


def now_iso():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def wake_all():
    for e in wakers:
        e.set()


# ------------------------------------------------------------------ database
def db():
    DB.parent.mkdir(parents=True, exist_ok=True)
    c = sqlite3.connect(DB, timeout=30)
    c.row_factory = sqlite3.Row
    return c


SCHEMA = """
    CREATE TABLE IF NOT EXISTS apikey (id INTEGER PRIMARY KEY, name TEXT, key TEXT, added INTEGER);
    CREATE TABLE IF NOT EXISTS game (universe INTEGER PRIMARY KEY, name TEXT, place_id INTEGER, icon TEXT DEFAULT '',
        key_id INTEGER, active INTEGER DEFAULT 1, labels TEXT DEFAULT '{}', added INTEGER,
        hidden TEXT DEFAULT '[]');
    CREATE TABLE IF NOT EXISTS live (universe INTEGER, ts INTEGER, playing INTEGER, visits INTEGER,
        favorites INTEGER, up INTEGER, down INTEGER, PRIMARY KEY (universe, ts));
    CREATE TABLE IF NOT EXISTS metric (universe INTEGER, name TEXT, gran TEXT, dim TEXT, val TEXT, time TEXT,
        value REAL, updated INTEGER, PRIMARY KEY (universe, name, gran, dim, val, time));
    CREATE TABLE IF NOT EXISTS setting (k TEXT PRIMARY KEY, v TEXT);
    CREATE TABLE IF NOT EXISTS session (hash TEXT PRIMARY KEY, expires INTEGER);
"""


def init_db():
    with db() as c:
        cols = [r[1] for r in c.execute("PRAGMA table_info(live)")]
        if cols and "universe" not in cols:
            migrate(c)
        c.executescript(SCHEMA)
        if "hidden" not in [r[1] for r in c.execute("PRAGMA table_info(game)")]:
            c.execute("ALTER TABLE game ADD COLUMN hidden TEXT DEFAULT '[]'")
        # older versions stored two-dimension values in whatever order Roblox sent them ("shop:sword|Sink" next to
        # "Sink|shop:sword"), which counted economy events twice – turn them round
        c.execute("UPDATE OR REPLACE metric SET val = substr(val, instr(val, '|') + 1) || '|' || substr(val, 1, instr(val, '|') - 1) "
                  "WHERE dim LIKE 'FlowType,%' AND (val LIKE '%|Source' OR val LIKE '%|Sink') "
                  "AND val NOT LIKE 'Source|%' AND val NOT LIKE 'Sink|%'")
    try:
        os.chmod(DB, 0o600)
    except OSError:
        pass


def migrate(c):
    """Database from the single-experience version: all data belongs to UNIVERSE_ID."""
    u = int(os.environ.get("UNIVERSE_ID") or 0)
    if not u:
        sys.exit("The database is from an older single-experience version. Set UNIVERSE_ID to that experience's "
                 "universe ID once and its data will be migrated.")
    c.executescript(f"""
        BEGIN;
        ALTER TABLE live RENAME TO live_old;
        ALTER TABLE metric RENAME TO metric_old;
        {SCHEMA}
        INSERT INTO live SELECT {u}, * FROM live_old;
        INSERT INTO metric SELECT {u}, * FROM metric_old;
        DROP TABLE live_old;
        DROP TABLE metric_old;
        COMMIT;
    """)
    print(f"Migrated old data to universe {u}", flush=True)


def setting(k, default=None):
    with db() as c:
        r = c.execute("SELECT v FROM setting WHERE k=?", (k,)).fetchone()
    return r["v"] if r else default


def set_setting(k, v):
    with db() as c:
        c.execute("INSERT OR REPLACE INTO setting VALUES (?,?)", (k, v))


GAME_SQL = ("SELECT g.*, COALESCE(k.key, '') AS api_key, k.name AS key_name FROM game g "
            "LEFT JOIN apikey k ON k.id = g.key_id")


def games(active_only=False):
    with db() as c:
        return [dict(r) for r in c.execute(
            GAME_SQL + (" WHERE g.active=1" if active_only else "") + " ORDER BY g.added, g.universe")]


def get_game(u):
    with db() as c:
        r = c.execute(GAME_SQL + " WHERE g.universe=?", (u,)).fetchone()
    return dict(r) if r else None


def api_keys():
    with db() as c:
        return [dict(r) for r in c.execute("SELECT * FROM apikey ORDER BY added, id")]


def save_key(name, key):
    key = (key or "").strip()
    if not key:
        raise ValueError("The API key is empty")
    with db() as c:
        return c.execute("INSERT INTO apikey (name, key, added) VALUES (?,?,?)",
                         ((name or "").strip()[:100] or "API key", key, int(time.time()))).lastrowid


# ------------------------------------------------------------------ Roblox
def get_json(url, data=None, headers=None):
    req = urllib.request.Request(url, data=json.dumps(data).encode() if data is not None else None,
                                 method="POST" if data is not None else "GET",
                                 headers={"Content-Type": "application/json", "User-Agent": "RobloxStatisticsDashboard/2",
                                          **(headers or {})})
    with urllib.request.urlopen(req, timeout=60) as r:
        return json.loads(r.read() or b"{}")


class ApiError(RuntimeError):
    def __init__(self, text, code=None):
        super().__init__(text)
        self.code = code


def place_to_universe(p):
    try:
        return get_json(f"https://apis.roblox.com/universes/v1/places/{p}/universe").get("universeId")
    except urllib.error.HTTPError:
        return None


def find_universe(text):
    text = (text or "").strip()
    if m := re.search(r"/experiences/(\d+)", text):
        return int(m.group(1))
    if m := re.search(r"/games/(\d+)", text):
        if u := place_to_universe(int(m.group(1))):
            return u
        raise ValueError("No experience found for that link")
    if not text.isdigit():
        raise ValueError("Paste a link to the experience, a place ID or a universe ID")
    n = int(text)
    if u := place_to_universe(n):
        return u
    if get_json(f"https://games.roblox.com/v1/games?universeIds={n}").get("data"):
        return n
    raise ValueError("No experience found with that ID")


def game_info(u):
    data = get_json(f"https://games.roblox.com/v1/games?universeIds={u}").get("data") or []
    if not data:
        raise ValueError(f"No experience found with universe ID {u}")
    icon = ""
    try:
        t = get_json(f"https://thumbnails.roblox.com/v1/games/icons?universeIds={u}"
                     "&size=150x150&format=Png&isCircular=false").get("data") or []
        icon = (t[0].get("imageUrl") or "") if t else ""
    except Exception:
        pass
    return {"name": data[0].get("name") or f"Experience {u}", "place_id": data[0].get("rootPlaceId"), "icon": icon}


def add_game(u, key_id=None):
    info = game_info(u)
    with db() as c:
        c.execute("INSERT INTO game (universe, name, place_id, icon, key_id, added) VALUES (?,?,?,?,?,?)",
                  (u, info["name"], info["place_id"], info["icon"], key_id, int(time.time())))
    wake_all()


def find_working_key(u):
    for k in api_keys():
        if test_key(u, k["key"])["ok"]:
            return k["id"]
    return None


def add_from_env():
    """UNIVERSE_ID + ROBLOX_API_KEY(_FILE) in the environment add that experience once; after that, use /admin."""
    u = int(os.environ.get("UNIVERSE_ID") or 0)
    if not u or get_game(u):
        return
    k = os.environ.get("ROBLOX_API_KEY", "").strip()
    f = os.environ.get("ROBLOX_API_KEY_FILE")
    if not k and f and Path(f).exists():
        k = Path(f).read_text(encoding="utf-8").strip()
    try:
        add_game(u, save_key("From environment", k) if k else None)
        print(f"Added experience {u} from environment variables", flush=True)
    except Exception as e:
        print(f"Could not add experience {u} from environment variables: {e}", flush=True)


api_lock = threading.Lock()  # one query at a time – parallel queries quickly hit HTTP 429


def analytics(u, k, body, endpoint="metrics"):
    with api_lock:
        for attempt in range(4):
            try:
                resp = get_json(f"{API}v1/universes/{u}/{endpoint}", body, {"x-api-key": k})
                for _ in range(40):
                    if resp.get("done", True):
                        break
                    time.sleep(3)
                    resp = get_json(API + resp["path"], headers={"x-api-key": k})
                break
            except urllib.error.HTTPError as e:
                if e.code == 429 and attempt < 3:
                    time.sleep(10 * (attempt + 1))
                    continue
                text = e.read().decode(errors="replace")[:300]
                raise ApiError(f"HTTP {e.code}: {text}", e.code) from None
    if "error" in resp:
        raise ApiError(str(resp["error"])[:300])
    return resp


def query(u, k, name, gran, dim, start, end):
    body = {"metric": name, "granularity": gran, "startTime": start.strftime("%Y-%m-%dT%H:00:00Z"),
            "endTime": end.strftime("%Y-%m-%dT%H:00:00Z")}
    if dim:
        body["breakdown"] = dim.split(",")  # several dimensions: "FlowType,ItemSku" -> val "Sink|shop:sword"
    resp = analytics(u, k, body)
    now = int(time.time())
    rows = []
    for series in resp.get("response", {}).get("values", []):
        # Roblox does not keep the requested dimension order (SponsoredAdsImpressions returns AdId first), so put
        # the values back in the order of `dim`
        bd = series.get("breakdowns") or []
        rank = {d: i for i, d in enumerate(dim.split(","))} if dim else {}
        bd = sorted(bd, key=lambda b: rank.get(b.get("dimension"), len(rank)))
        val = "|".join(str(b.get("value", b.get("values", ""))) for b in bd)
        for p in series.get("dataPoints", []):
            if isinstance(p.get("value"), (int, float)):
                rows.append((u, name, gran, dim, val, p["time"], float(p["value"]), now))
    with db() as c:
        c.executemany("INSERT OR REPLACE INTO metric VALUES (?,?,?,?,?,?,?,?)", rows)
    return len(rows)


def iso(t):
    return t.strftime("%Y-%m-%dT%H:00:00Z")


def utc_day(t):
    return t.replace(hour=0, minute=0, second=0, microsecond=0)


def day_span(frm="", to=""):
    """ISO date/time strings (empty = default) -> whole UTC days (start, end), end exclusive and at most tomorrow."""
    def parse(v):
        t = datetime.fromisoformat(v.replace("Z", "+00:00"))
        return t.replace(tzinfo=timezone.utc) if t.tzinfo is None else t.astimezone(timezone.utc)
    tomorrow = utc_day(datetime.now(timezone.utc)) + timedelta(days=1)
    end = parse(to) if to else tomorrow
    end = min(tomorrow, end if end == utc_day(end) else utc_day(end) + timedelta(days=1))
    start = utc_day(parse(frm)) if frm else end - timedelta(days=DEFAULT_DAYS + 1)
    if not timedelta(days=1) <= end - start <= timedelta(days=400):
        raise ValueError("The period must be between 1 and 400 days")
    return start, end


def cached(key, fetch, force=False):
    hit = range_cache.get(key)
    if hit and not force and time.time() - hit[0] < RANGE_TTL:
        return hit[1]
    with range_lock:
        hit = range_cache.get(key)
        if hit and not force and time.time() - hit[0] < RANGE_TTL:
            return hit[1]
        now = time.time()
        if not force:
            range_misses[:] = [t for t in range_misses if now - t < 600]
            if len(range_misses) >= 60:
                raise ValueError("Too many different periods asked for – try again in a few minutes")
            range_misses.append(now)
        data = fetch()
        range_cache[key] = (time.time(), data)
        if len(range_cache) > 500:
            for old in sorted(range_cache, key=lambda x: range_cache[x][0])[:100]:
                range_cache.pop(old, None)
        return data


def unique_total(u, k, name, dim, start, end, force=False):
    """{"total": n} or {dimension value: n} – unique players over the whole period."""
    def fetch():
        body = {"metric": name, "granularity": "None", "startTime": iso(start), "endTime": iso(end)}
        if dim:
            body["breakdown"] = [dim]
        out = {}
        for series in analytics(u, k, body).get("response", {}).get("values", []):
            v = str((series.get("breakdowns") or [{}])[0].get("value", "")) if dim else "total"
            # Roblox sometimes splits the period into several data points, so add them up
            out[v] = out.get(v, 0) + sum(p["value"] for p in series.get("dataPoints", [])
                                         if isinstance(p.get("value"), (int, float)))
        return out
    return cached(("unique", u, name, dim, start, end), fetch, force)


def funnel_steps(u, k, start, end, force=False):
    """{funnel: [{step, name, users, step_rate, churn, overall}]} over the period."""
    def fetch():
        span = {"startTime": iso(start), "endTime": iso(end)}
        resp = analytics(u, k, {"metric": FUNNEL, "dimensions": ["FunnelName"], **span}, "dimension-values")
        names = [str(v["value"]) for d in resp.get("response", {}).get("values", []) for v in d.get("values", [])]
        out, errors = {}, []
        for f in names:
            body = {"metric": FUNNEL, "granularity": "None", "breakdown": ["FunnelStep"], **span,
                    "filter": [{"dimension": "FunnelName", "values": [f], "operation": "In"}]}
            try:
                resp = analytics(u, k, body)
            except ApiError as e:
                if key_error(e):
                    raise
                errors.append(str(e)[:200])  # one failing funnel must not stop the rest
                continue
            steps = {}
            for series in resp.get("response", {}).get("values", []):
                b = (series.get("breakdowns") or [{}])[0]
                step = str(b.get("value", ""))
                # Roblox sometimes splits the period into several data points (e.g. 137 + 55 instead of 192)
                pts = [p["value"] for p in series.get("dataPoints", []) if isinstance(p.get("value"), (int, float))]
                if pts:
                    steps[step] = {"step": step, "name": b.get("displayValue") or step, "users": float(sum(pts))}
            order = lambda x: (0, int(x)) if x.isdigit() else (1, x)
            rows = [steps[x] for x in sorted(steps, key=order)]
            first = rows[0]["users"] if rows else 0
            for i, r in enumerate(rows):
                prev = rows[i - 1]["users"] if i else r["users"]
                r["step_rate"] = r["users"] / prev if prev else 0
                r["churn"] = 1 - r["step_rate"] if i else 0
                r["overall"] = r["users"] / first if first else 0
            out[f] = rows
            time.sleep(1)
        if errors and not out:
            raise ApiError(errors[0])
        return out
    return cached(("funnels", u, start, end), fetch, force)


def warm_default_period(u, k):
    """Fetches the totals for the dashboard's default period ahead, so it opens without waiting for Roblox."""
    start, end = day_span()
    for name in sorted(UNIQUE - {"DailyActiveUsers"}):
        unique_total(u, k, name, "", start, end, True)
    for name in ("UniqueUsersWithPlaySessions", "QualifiedUniqueUsersWithPlaySessions"):
        unique_total(u, k, name, "AcquisitionSource", start, end, True)
    unique_total(u, k, "DailyActiveUsers", "Country", start, end, True)
    funnel_steps(u, k, start, end, True)


def key_error(e):
    if getattr(e, "code", None) == 401:
        return "The API key is invalid or has expired"
    if getattr(e, "code", None) == 403:
        return "The API key lacks the universe.analytics:read permission for this experience"
    return None


def test_key(u, k):
    if not k:
        return {"ok": False, "text": "No API key saved"}
    end = datetime.now(timezone.utc).replace(minute=0, second=0, microsecond=0)
    try:
        analytics(u, k, {"metric": "DailyActiveUsers", "granularity": "OneDay",
                         "startTime": (end - timedelta(days=3)).strftime("%Y-%m-%dT%H:00:00Z"),
                         "endTime": end.strftime("%Y-%m-%dT%H:00:00Z")})
    except ApiError as e:
        return {"ok": False, "text": key_error(e) or str(e)[:200]}
    except Exception as e:
        return {"ok": False, "text": str(e)[:200]}
    out = {"ok": True, "text": "The API key works"}
    try:
        info = get_json("https://apis.roblox.com/api-keys/v1/introspect", {"apiKey": k})
        if info.get("expirationTimeUtc"):
            out["expires"] = info["expirationTimeUtc"][:10]
            out["text"] += f" (expires {out['expires']})"
    except Exception:
        pass
    return out


# ------------------------------------------------------------------ fetching
def run_live():
    gs = games(active_only=True)
    if not gs:
        return
    ids = ",".join(str(g["universe"]) for g in gs)
    info = {d["id"]: d for d in get_json(f"https://games.roblox.com/v1/games?universeIds={ids}").get("data", [])}
    votes = {d["id"]: d for d in get_json(f"https://games.roblox.com/v1/games/votes?universeIds={ids}").get("data", [])}
    now = int(time.time())
    with db() as c:
        for g in gs:
            u = g["universe"]
            if u not in info:
                continue
            i, v = info[u], votes.get(u, {})
            c.execute("INSERT OR REPLACE INTO live VALUES (?,?,?,?,?,?,?)",
                      (u, now, i.get("playing", 0), i.get("visits", 0), i.get("favoritedCount", 0),
                       v.get("upVotes", 0), v.get("downVotes", 0)))
            if i.get("name") and i["name"] != g["name"]:
                c.execute("UPDATE game SET name=? WHERE universe=?", (i["name"], u))
            st(u)["live"] = now_iso()
    global icons_checked
    if now - icons_checked >= 1800:
        icons_checked = now
        try:
            t = get_json(f"https://thumbnails.roblox.com/v1/games/icons?universeIds={ids}"
                         "&size=150x150&format=Png&isCircular=false").get("data") or []
            with db() as c:
                for d in t:
                    if d.get("state") == "Completed" and d.get("imageUrl"):
                        c.execute("UPDATE game SET icon=? WHERE universe=?", (d["imageUrl"], d.get("targetId")))
        except Exception as e:
            print(f"Icons: {e}", flush=True)


icons_checked = 0


def run_metrics(metrics, days_back, kind):
    end = datetime.now(timezone.utc).replace(minute=0, second=0, microsecond=0) + timedelta(hours=1)
    if kind == "day":
        end = end.replace(hour=0) + timedelta(days=1)
    start = end - timedelta(days=days_back)
    for g in games(active_only=True):
        u, k, S = g["universe"], g["api_key"], st(g["universe"])
        if not k:
            continue
        jobs = [(name, gran, dim, None) for name, gran, dim in metrics]
        if kind == "day":
            jobs.append(("Totals for the default period", "None", "", "warm"))
        for name, gran, dim, special in jobs:
            key = f"{name}/{dim}" if dim else name
            try:
                if special == "warm":
                    warm_default_period(u, k)
                else:
                    query(u, k, name, gran, dim,
                          max(start, end - timedelta(days=27)) if name in SHORT_RETENTION else start, end)
                S["errors"].pop(key, None)
                S["errors"].pop("api_key", None)
            except ApiError as e:
                if text := key_error(e):  # bad key – no point asking for the rest
                    S["errors"]["api_key"] = text
                    break
                S["errors"][key] = str(e)[:200]
            except Exception as e:  # one unavailable metric must not stop the rest
                S["errors"][key] = str(e)[:200]
            time.sleep(1.5)
        S[kind] = now_iso()


def schedule(name, minutes, fn):
    wake = threading.Event()
    wakers.append(wake)

    def loop():
        while True:
            try:
                fn()
                job_errors.pop(name, None)
            except Exception:
                job_errors[name] = traceback.format_exc(limit=1)[-300:]
            wake.wait(max(30, minutes * 60))
            wake.clear()
    threading.Thread(target=loop, daemon=True, name=name).start()


# ------------------------------------------------------------------ login
def hash_password(p, salt=None):
    salt = salt or secrets.token_hex(16)
    h = hashlib.pbkdf2_hmac("sha256", p.encode(), salt.encode(), 200_000).hex()
    return f"pbkdf2${salt}${h}"


def check_password(p):
    stored = setting("password", "")
    if stored.count("$") != 2:
        return False
    return hmac.compare_digest(hash_password(p, stored.split("$")[1]), stored)


def reset_password():
    set_setting("password", hash_password(DEFAULT_PASSWORD))
    set_setting("must_change", "1")
    with db() as c:
        c.execute("DELETE FROM session")


def init_password():
    if not setting("password"):
        reset_password()
        print(f"Admin password is '{DEFAULT_PASSWORD}' – you must change it at first login on /admin", flush=True)


def token_hash(t):
    return hashlib.sha256(t.encode()).hexdigest()


def access_info():
    return {"private": setting("private") == "1", "has_token": bool(setting("read_token"))}


def new_session():
    t = secrets.token_urlsafe(32)
    with db() as c:
        c.execute("DELETE FROM session WHERE expires < ?", (int(time.time()),))
        c.execute("INSERT INTO session VALUES (?,?)", (token_hash(t), int(time.time()) + SESSION_DAYS * 86400))
    return t


def session_cookie(t):
    return f"{COOKIE}={t}; Path=/; Max-Age={SESSION_DAYS * 86400}; HttpOnly; SameSite=Strict"


# ------------------------------------------------------------------ web
def latest_day(c, u, name, dim=""):
    r = c.execute("SELECT time, value FROM metric WHERE universe=? AND name=? AND gran='OneDay' AND dim=? AND val='' "
                  "ORDER BY time DESC LIMIT 1", (u, name, dim)).fetchone()
    return {"time": r["time"][:10], "value": r["value"]} if r else None


def summary(u):
    g = get_game(u) or {}
    day_ago = int(time.time()) - 86400
    with db() as c:
        l = c.execute("SELECT * FROM live WHERE universe=? ORDER BY ts DESC LIMIT 1", (u,)).fetchone()
        prev = c.execute("SELECT * FROM live WHERE universe=? AND ts <= ? ORDER BY ts DESC LIMIT 1",
                         (u, day_ago)).fetchone()
        peak = c.execute("SELECT MAX(playing) m FROM live WHERE universe=? AND ts >= ?", (u, day_ago)).fetchone()
        live = dict(l) if l else None
        if live:
            live.pop("universe")
        out = {"game": {"universe": u, "name": g.get("name")},
               "live": live,
               "visits_24h": (l["visits"] - prev["visits"]) if l and prev else None,
               "peak_24h": peak["m"] if peak else None}
        for n in ["UniqueUsersWithImpressions", "ImpressionCVR", "QualifiedEndToEndCVR", "DailyActiveUsers",
                  "Visits", "AverageSessionLengthMinutes", "AveragePlayTimeMinutesPerDAU", "ForwardD1Retention",
                  "ForwardD7Retention", "DailyRevenue"]:
            out[n] = latest_day(c, u, n)
    S = st(u)
    out["status"] = {k: v for k, v in S.items() if k != "errors"}
    out["errors"] = len(S["errors"])
    return out


def public_game(g):
    return {"universe": g["universe"], "name": g["name"], "place_id": g["place_id"], "icon": g["icon"],
            "active": bool(g["active"]), "has_key": bool(g["api_key"]), "labels": json.loads(g["labels"] or "{}"),
            "hidden": json.loads(g["hidden"] or "[]")}


def key_hint(k):
    return ("••••" + k[-4:]) if k else ""


def admin_key(k, gs):
    return {"id": k["id"], "name": k["name"], "hint": key_hint(k["key"]),
            "games": [g["name"] for g in gs if g["key_id"] == k["id"]]}


def admin_game(g):
    S = st(g["universe"])
    return {**public_game(g), "key_id": g["key_id"], "key_name": g["key_name"], "key_hint": key_hint(g["api_key"]),
            "status": {"live": S["live"], "hour": S["hour"], "day": S["day"]},
            "key_error": S["errors"].get("api_key"),
            "errors": {m: t for m, t in S["errors"].items() if m != "api_key" and '"code":2001' not in t}}


class Web(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def send(self, code, body, ctype="application/json; charset=utf-8", cookie=None):
        data = body if isinstance(body, bytes) else json.dumps(body, ensure_ascii=False).encode()
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        if cookie is not None:
            self.send_header("Set-Cookie", cookie)
        self.end_headers()
        self.wfile.write(data)

    def session(self):
        t = SimpleCookie(self.headers.get("Cookie", "")).get(COOKIE)
        if not t:
            return None
        h = token_hash(t.value)
        with db() as c:
            r = c.execute("SELECT 1 FROM session WHERE hash=? AND expires > ?", (h, int(time.time()))).fetchone()
        return h if r else None

    def require_admin(self, allow_must_change=False):
        """Sends 401/403 and returns True when the request is not allowed (send() itself returns None)."""
        if not self.session():
            self.send(401, {"error": "Not logged in"})
            return True
        if not allow_must_change and setting("must_change") == "1":
            self.send(403, {"error": "Change the password first", "must_change": True})
            return True
        return False

    def read_allowed(self):
        """The dashboard is public unless "Require login" is on; then it needs the admin session or the read token."""
        if setting("private") != "1" or self.session():
            return True
        auth, stored = self.headers.get("Authorization", ""), setting("read_token")
        return bool(stored and auth.startswith("Bearer ") and hmac.compare_digest(token_hash(auth[7:].strip()), stored))

    def redirect(self, to):
        self.send_response(302)
        self.send_header("Location", to)
        self.send_header("Content-Length", "0")
        self.send_header("Cache-Control", "no-store")
        self.end_headers()

    def selected_game(self, q):
        if q.get("game", "").isdigit():
            return int(q["game"])
        gs = games()
        return gs[0]["universe"] if gs else None

    def do_GET(self):
        url = urlparse(self.path)
        q = {k: v[0] for k, v in parse_qs(url.query).items()}
        try:
            if url.path in ("/", "/index.html"):
                if not self.read_allowed():
                    return self.redirect("/admin?next=/")
                return self.send(200, (STATIC / "index.html").read_bytes(), "text/html; charset=utf-8")
            if url.path == "/healthz":
                return self.send(200, {"ok": True})
            if url.path in ("/admin", "/admin.html"):
                return self.send(200, (STATIC / "admin.html").read_bytes(), "text/html; charset=utf-8")
            if url.path == "/manifest.webmanifest":
                return self.send(200, (STATIC / "manifest.webmanifest").read_bytes(), "application/manifest+json")
            if url.path in ("/favicon.ico", "/apple-touch-icon.png") or url.path.startswith("/icons/"):
                name = {"/favicon.ico": "favicon-32.png"}.get(url.path, url.path.rsplit("/", 1)[-1])
                if name in ICONS:
                    return self.send(200, (STATIC / "icons" / name).read_bytes(), "image/png")
            if url.path.startswith("/api/") and not url.path.startswith("/api/admin/") and url.path != "/api/me" \
                    and not self.read_allowed():
                return self.send(401, {"error": "This dashboard needs a login or a read token"})
            if url.path == "/api/games":
                return self.send(200, [public_game(g) for g in games()])
            if url.path == "/api/me":
                return self.send(200, {"logged_in": bool(self.session()), "must_change": setting("must_change") == "1"})
            if url.path == "/api/admin/games":
                if self.require_admin():
                    return
                return self.send(200, [admin_game(g) for g in games()])
            if url.path == "/api/admin/access":
                if self.require_admin():
                    return
                return self.send(200, access_info())
            if url.path == "/api/admin/keys":
                if self.require_admin():
                    return
                gs = games()
                return self.send(200, [admin_key(k, gs) for k in api_keys()])
            u = self.selected_game(q)
            if url.path == "/api/summary":
                return self.send(200, summary(u)) if u else self.send(404, {"error": "No experiences added"})
            if url.path == "/api/status":
                g = get_game(u) if u else None
                return self.send(200, {**st(u), "has_key": bool(g and g["api_key"]), "job_errors": job_errors})
            if url.path == "/api/live":
                # live samples (every 2 min) grouped into buckets of `bucket` seconds: highest player count, and the
                # cumulative visit counter at the start and end of the bucket
                now = int(time.time())
                t1 = int(float(q.get("to") or now))
                t0 = int(float(q.get("from") or t1 - 86400))
                b = max(60, int(float(q.get("bucket") or 300)), (t1 - t0) // 3000)
                with db() as c:
                    rows = [dict(r) for r in c.execute(
                        "SELECT (ts / ?) * ? AS ts, MAX(playing) AS playing, MIN(visits) AS visits_min, "
                        "MAX(visits) AS visits FROM live WHERE universe=? AND ts >= ? AND ts < ? GROUP BY 1 ORDER BY 1",
                        (b, b, u, t0, t1))]
                return self.send(200, {"bucket": b, "rows": rows})
            if url.path == "/api/metric":
                # rows with from <= time < to (ISO); `days` back from now when no from is given
                name, gran, dim = q.get("name", ""), q.get("gran", "OneDay"), q.get("dim", "")
                since = q.get("from") or (datetime.now(timezone.utc) - timedelta(days=float(q.get("days", 30)))).isoformat()
                until = q.get("to") or "9999"
                with db() as c:
                    rows = [dict(r) for r in c.execute(
                        "SELECT val, time, value FROM metric WHERE universe=? AND name=? AND gran=? AND dim=? "
                        "AND time >= ? AND time < ? ORDER BY time", (u, name, gran, dim, since[:19], until[:19]))]
                return self.send(200, rows)
            if url.path in ("/api/unique", "/api/funnels"):
                # totals over whole UTC days, asked from Roblox on demand (cached)
                g = get_game(u) if u else None
                if not g or not g["api_key"]:
                    return self.send(404, {"error": "No API key for this experience"})
                start, end = day_span(q.get("from", ""), q.get("to", ""))
                span = {"from": start.date().isoformat(), "to": (end - timedelta(days=1)).date().isoformat()}
                try:
                    if url.path == "/api/funnels":
                        return self.send(200, {**span, "funnels": funnel_steps(u, g["api_key"], start, end)})
                    name, dim = q.get("name", ""), q.get("dim", "")
                    if name not in UNIQUE or dim not in UNIQUE_DIMS:
                        return self.send(400, {"error": "Unknown metric"})
                    return self.send(200, {**span, "values": unique_total(u, g["api_key"], name, dim, start, end)})
                except ApiError as e:
                    return self.send(502, {"error": key_error(e) or str(e)[:300]})
            if url.path == "/api/thumbs":
                # thumbnail asset id -> image url (assetdelivery needs a login, the thumbnails API does not)
                ids = [i for i in q.get("ids", "").split(",") if i.isdigit()][:50]
                now = time.time()
                todo = [i for i in ids if now - thumb_cache.get(i, (0, ""))[0] > 86400]
                if todo:
                    try:
                        t = get_json("https://thumbnails.roblox.com/v1/assets?size=768x432&format=Png&isCircular=false"
                                     f"&returnPolicy=PlaceHolder&assetIds={','.join(todo)}").get("data", [])
                        for d in t:
                            if d.get("imageUrl"):
                                thumb_cache[str(d["targetId"])] = (now, d["imageUrl"])
                    except Exception:
                        pass
                return self.send(200, {i: thumb_cache[i][1] for i in ids if i in thumb_cache})
            return self.send(404, {"error": "Not found"})
        except ValueError as e:
            return self.send(400, {"error": str(e)[:300]})
        except Exception as e:
            return self.send(500, {"error": str(e)[:300]})

    def body(self):
        # JSON only: a plain form on another site cannot send application/json without a CORS preflight
        if not self.headers.get("Content-Type", "").startswith("application/json"):
            raise ValueError("Content-Type must be application/json")
        n = int(self.headers.get("Content-Length") or 0)
        if n > 65536:
            raise ValueError("Request too large")
        return json.loads(self.rfile.read(n) or b"{}")

    def do_POST(self):
        url = urlparse(self.path)
        try:
            b = self.body()
            if url.path == "/api/login":
                return self.login(b)
            if url.path == "/api/logout":
                if h := self.session():
                    with db() as c:
                        c.execute("DELETE FROM session WHERE hash=?", (h,))
                return self.send(200, {"ok": True}, cookie=f"{COOKIE}=; Path=/; Max-Age=0; HttpOnly; SameSite=Strict")
            if url.path == "/api/password":
                if self.require_admin(allow_must_change=True):
                    return
                return self.change_password(b)
            if self.require_admin():
                return
            if url.path == "/api/admin/access":
                if "private" in b:
                    set_setting("private", "1" if b["private"] else "0")
                return self.send(200, access_info())
            if url.path == "/api/admin/access/token":
                # shown once; only its hash is kept
                t = secrets.token_urlsafe(32)
                set_setting("read_token", token_hash(t))
                return self.send(200, {**access_info(), "token": t})
            if url.path == "/api/admin/access/token/delete":
                set_setting("read_token", "")
                return self.send(200, access_info())
            if url.path == "/api/admin/games":
                return self.create_game(b)
            if url.path == "/api/admin/keys":
                kid = save_key(b.get("name"), b.get("key"))
                return self.send(200, {"id": kid})
            if m := re.fullmatch(r"/api/admin/keys/(\d+)(/delete)?", url.path):
                kid = int(m.group(1))
                with db() as c:
                    if m.group(2):
                        c.execute("UPDATE game SET key_id=NULL WHERE key_id=?", (kid,))
                        c.execute("DELETE FROM apikey WHERE id=?", (kid,))
                    else:
                        if b.get("name"):
                            c.execute("UPDATE apikey SET name=? WHERE id=?", (str(b["name"]).strip()[:100], kid))
                        if (b.get("key") or "").strip():
                            c.execute("UPDATE apikey SET key=? WHERE id=?", (b["key"].strip(), kid))
                            wake_all()
                return self.send(200, {"ok": True})
            if m := re.fullmatch(r"/api/admin/games/(\d+)(/test|/delete)?", url.path):
                u, action = int(m.group(1)), m.group(2)
                g = get_game(u)
                if not g:
                    return self.send(404, {"error": "Experience not found"})
                if action == "/test":
                    return self.send(200, test_key(u, g["api_key"]))
                if action == "/delete":
                    with db() as c:
                        for t in ("game", "live", "metric"):
                            c.execute(f"DELETE FROM {t} WHERE universe=?", (u,))
                    status.pop(u, None)
                    return self.send(200, {"ok": True})
                return self.update_game(u, b)
            return self.send(404, {"error": "Not found"})
        except ValueError as e:
            return self.send(400, {"error": str(e)[:300]})
        except Exception as e:
            return self.send(500, {"error": str(e)[:300]})

    def login(self, b):
        # behind a Cloudflare Tunnel every request comes from the tunnel container; Cloudflare sets the real client IP
        ip = self.headers.get("CF-Connecting-IP") or self.client_address[0]
        now = time.time()
        recent = [t for t in failed_logins.get(ip, []) if t > now - 600]
        if len(recent) >= 10:
            return self.send(429, {"error": "Too many attempts – try again in a few minutes"})
        if not check_password(str(b.get("password", ""))):
            failed_logins[ip] = recent + [now]
            time.sleep(1)
            return self.send(401, {"error": "Wrong password"})
        failed_logins.pop(ip, None)
        return self.send(200, {"ok": True, "must_change": setting("must_change") == "1"},
                         cookie=session_cookie(new_session()))

    def change_password(self, b):
        if not check_password(str(b.get("current", ""))):
            return self.send(400, {"error": "Current password is wrong"})
        new = str(b.get("new", ""))
        if len(new) < 8:
            return self.send(400, {"error": "The new password must be at least 8 characters"})
        if new == DEFAULT_PASSWORD:
            return self.send(400, {"error": "Choose something other than the default password"})
        set_setting("password", hash_password(new))
        set_setting("must_change", "0")
        with db() as c:
            c.execute("DELETE FROM session")
        return self.send(200, {"ok": True}, cookie=session_cookie(new_session()))

    def key_choice(self, u, b):
        """key: "auto" (try saved keys), "none", "new" (with new_key/new_key_name) or a saved key's id."""
        choice = str(b.get("key", "auto"))
        if choice == "new":
            return save_key(b.get("new_key_name"), b.get("new_key"))
        if choice == "none":
            return None
        if choice == "auto":
            return find_working_key(u)
        if not choice.isdigit() or not any(k["id"] == int(choice) for k in api_keys()):
            raise ValueError("Unknown API key")
        return int(choice)

    def create_game(self, b):
        u = find_universe(b.get("text"))
        if get_game(u):
            return self.send(400, {"error": "That experience is already added"})
        kid = self.key_choice(u, b)
        add_game(u, kid)
        g = get_game(u)
        test = test_key(u, g["api_key"]) if kid else None
        if test and test["ok"] and b.get("key", "auto") == "auto":
            test["text"] = f"Found a working saved key: {g['key_name']}. " + test["text"]
        return self.send(200, {"universe": u, "test": test})

    def update_game(self, u, b):
        with db() as c:
            if "key" in b:
                c.execute("UPDATE game SET key_id=? WHERE universe=?", (self.key_choice(u, b), u))
                st(u)["errors"].clear()
            if "active" in b:
                c.execute("UPDATE game SET active=? WHERE universe=?", (1 if b["active"] else 0, u))
            if "labels" in b:
                labels = b["labels"]
                if not isinstance(labels, dict) or len(labels) > 2000:
                    raise ValueError("Labels must be an object of key → name")
                labels = {str(k)[:200]: str(v)[:200] for k, v in labels.items()}
                c.execute("UPDATE game SET labels=? WHERE universe=?", (json.dumps(labels, ensure_ascii=False), u))
            if "hidden" in b:
                # dashboard boxes (data-box in index.html) that are switched off for this experience
                hidden = b["hidden"]
                if not isinstance(hidden, list) or len(hidden) > 200 or                         not all(isinstance(h, str) and re.fullmatch(r"[a-z0-9-]{1,40}", h) for h in hidden):
                    raise ValueError("Hidden boxes must be a list of box names")
                c.execute("UPDATE game SET hidden=? WHERE universe=?", (json.dumps(sorted(set(hidden))), u))
        if "key" in b or b.get("active"):
            wake_all()
        g = get_game(u)
        return self.send(200, {**admin_game(g), "test": test_key(u, g["api_key"]) if g["api_key"] and "key" in b else None})


def drop_privileges():
    """The Docker image starts as root only to give the data folder to APP_UID (volumes made by older versions belong
    to root), then runs as that user."""
    uid = os.environ.get("APP_UID")
    if not uid or not hasattr(os, "geteuid") or os.geteuid() != 0:
        return
    uid, gid = int(uid), int(os.environ.get("APP_GID", uid))
    DB.parent.mkdir(parents=True, exist_ok=True)
    for root, _, files in os.walk(DB.parent):
        for path in [root, *(os.path.join(root, f) for f in files)]:
            os.chown(path, uid, gid)
    os.setgroups([])
    os.setgid(gid)
    os.setuid(uid)


def main():
    drop_privileges()
    init_db()
    if "--reset-password" in sys.argv:
        reset_password()
        print(f"Admin password reset to '{DEFAULT_PASSWORD}'; it must be changed at next login.")
        return
    init_password()
    add_from_env()
    schedule("live", LIVE_MIN, run_live)
    schedule("hour", HOUR_MIN, lambda: run_metrics(HOURLY, HOURLY_BACK, "hour"))
    schedule("day", DAY_MIN, lambda: run_metrics(DAILY, DAY_BACK, "day"))
    print(f"Roblox Statistics Dashboard on port {PORT} – {len(games())} experience(s)", flush=True)
    ThreadingHTTPServer(("0.0.0.0", PORT), Web).serve_forever()


if __name__ == "__main__":
    main()
