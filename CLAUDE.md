# Roblox Statistics Dashboard – notes for Claude

Self-hosted analytics dashboard for Roblox experiences, open source (MIT). Everything user-facing, the code and the
README are in English. Personal deployment notes live in `CLAUDE.local.md` (gitignored).

## Structure
- `app.py`: Python standard library only. Background threads fetch data, SQLite in `data/stats.db`, and a
  `ThreadingHTTPServer` serves `static/index.html` (dashboard), `static/admin.html` (settings) and `/api/*`.
- Tables: `game` (experiences, `key_id` → `apikey`), `apikey` (Open Cloud keys, plain text), `live` and `metric`
  (both keyed by `universe`), `setting` (password hash, `must_change`), `session` (sha256 of the session token).
- Fetching: live every 2 min for all active experiences in one call (public `games.roblox.com`, no key); hourly
  metrics every 15 min and daily every 60 min (Open Cloud Analytics Query API, per experience with its key; daily
  data lags 1–3 days). Analytics calls go through `api_lock` one at a time and retry on HTTP 429.
- `static/index.html`: Chart.js 4.4.1, dark theme. `draw(id, type, labels, datasets, opt)` draws every chart; a
  dataset can have `fmt` (tooltip format) and `color`. All data calls go through `api()`, which adds `?game=`.
- Labels per experience (`game.labels`, JSON) name Robux product IDs and economy `ItemSku` values or their prefixes.
- The period picker (`range` in `index.html`: 24 h, 7/30/90 d, custom UTC days, kept in the URL) drives every section
  except the highly-engaged estimate and the live tiles. Unique players (`/api/unique`) and funnels (`/api/funnels`)
  cannot be summed from daily rows, so the server asks Roblox for one total over whole UTC days (granularity `None`)
  on demand, caches it (`cached()`, 2 h, limited misses since the dashboard has no login) and the daily job fetches
  the default 30-day period ahead (`warm_default_period`). Country only works with DailyActiveUsers (over a period
  it counts each player once); the map is chartjs-chart-geo with world-atlas shapes (ISO numeric ids, `ISO_NUM`).
- Funnels (`funnel_steps`): `FunnelName` is filter-only, so the names come from the `dimension-values` endpoint, then
  each funnel is queried (FunnelUserTotalCount, breakdown `FunnelStep`). Roblox sometimes splits the period into
  several data points, so they are summed; the rates are computed from the counts.
- Metric and dimension list: https://create.roblox.com/docs/cloud/guides/analytics/metrics. Rate limits come back
  as `{"done": true, "error": {"code": 429}}` inside a 200 response – a probe that only looks at `values` reads them
  as "no data". "Highly engaged players" ≈ MonthlyActiveUsers with UserSegmentationEngagementLevel Medium+High.
  Ads: SponsoredAdsSpendUsd/Impressions/Clicks by `CampaignId,AdId` (campaign and ad names need the Ads API, so they come from labels).
- Performance metrics (ClientCrashCount, ServerCrashCount, PeakConcurrentPlayers…) often give error 2001 "Query is
  not available for Universe" – Roblox only offers them for some experiences. 2001 is filtered out of the error lists
  and the Stability section hides itself without data. Stability uses daily values per OperatingSystem only: hourly
  ClientCrashCount shows ~1 every hour even when the day total is 4–7. ClientMemoryUsageAvg is in bytes. Thumbnail images go through `/api/thumbs` (thumbnails API);
  `assetdelivery.roblox.com` needs a login.

- Docker: `docker-compose.yml` pulls `ghcr.io/ehsahog/roblox-statistics-dashboard` (built by
  `.github/workflows/docker.yml`, amd64+arm64; only tags `v*` publish, as the version and `latest`); `docker-compose.build.yml`
  builds from source. The container starts as root and `drop_privileges()` chowns the data folder to `APP_UID`
  (1000) before switching user. `/healthz` is the health check.

- Branches: work on `dev` (commit, push and deploy the home server from it). `main` only holds releases: merge `dev`
  into `main`, add the version to `CHANGELOG.md` and tag `vX.Y.Z` on main, which publishes the image.

## Security rules
- Never return an API key from any endpoint; the UI only gets `key_hint` (last four characters).
- The dashboard and read endpoints are public unless the `private` setting is on ("Require login" in /admin); then
  `read_allowed()` needs the session or `Authorization: Bearer <read token>` (only its sha256 is stored, `read_token`).
- Admin endpoints require a session cookie and a changed default password (`must_change`). POST bodies must be
  `application/json` (CSRF guard together with `SameSite=Strict`).
- Escape anything from Roblox (experience names, SKUs) before putting it in `innerHTML`.
- Never read, write or show the value of an API key file or `.env`.

## Tools
`python -X utf8 tools/query.py <universe> [days] [METRIC …]` queries metrics directly from the API, to try new
queries before adding them to `app.py`. Reads `ROBLOX_API_KEY` or `.roblox_api_key`.

## Testing
Run locally against a copy of the database in the scratchpad (never `data/stats.db` directly), e.g.
`DB_PATH=<copy> PORT=8791 python -X utf8 app.py`, and check `/` and `/admin` in the browser: no console errors,
charts have data.
