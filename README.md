# Roblox Statistics Dashboard

[![Docker image](https://github.com/ehsahog/roblox-statistics-dashboard/actions/workflows/docker.yml/badge.svg)](https://github.com/ehsahog/roblox-statistics-dashboard/actions/workflows/docker.yml)

A self-hosted dashboard for your Roblox experiences. It collects live numbers and Open Cloud Analytics in the
background, keeps them in SQLite and shows them on one page. You can add several experiences and switch between them.
Everything on the page follows the period picked at the top right: the last 24 hours, 7, 30 or 90 days, or your own
dates (whole UTC days, like Roblox's daily data).

- **Live** (every 2 min, no API key needed): players online, total visits, favorites, likes, visits per hour.
- **Daily** (Open Cloud): impressions → clicks → plays funnel, daily active users, platforms, new vs. returning,
  play time, retention, revenue, age groups.
- **Road to all ages**: an estimate of Creator Hub's "highly engaged players" (target 100) – monthly active users who
  played on 2 or more of the last 7 days. Roblox does not publish the exact metric; this one matches it within a few
  players, a day or two behind.
- **Ads and player sources** (Open Cloud): Roblox Ads spend, impressions and clicks per campaign and per ad, cost per click and per
  player, and players per acquisition source (sponsored ads, home recommendations, friends…).
- **Players by country** (Open Cloud): a world map and the top countries, unique players over the period.
- **Funnels** (Open Cloud): users, step conversion, churn and total conversion per step over the period.
- **Hourly** (Open Cloud): impressions and plays per thumbnail, Robux per product.
- **Stability** (Open Cloud, daily): client and server crashes, the share of players crashing within 15 minutes and
  average client memory, per operating system. Roblox only offers these for some experiences; the section hides
  itself without data.
- **In-game economy** (optional): most bought items and where the money comes from, if your experience logs
  economy events.

One Python file, standard library only, plus Chart.js in the browser. Runs fine on a Raspberry Pi or a small home
server. Docker images are published for `linux/amd64` and `linux/arm64`.

![The dashboard](docs/screenshot.jpg)

> This is an independent, community-made tool. It is not affiliated with, endorsed or sponsored by Roblox
> Corporation. "Roblox" is a trademark of Roblox Corporation.

## Quick start (Docker)

You need a machine with [Docker](https://docs.docker.com/engine/install/) and Docker Compose. Download the compose
file and start it:

```bash
mkdir roblox-stats && cd roblox-stats
curl -O https://raw.githubusercontent.com/ehsahog/roblox-statistics-dashboard/main/docker-compose.yml
docker compose up -d
```

Open `http://<your-server>:8080/admin` and log in with the default password **`admin`**. You must choose a new
password at the first login. (The default password is also printed in the container log on first start.)

Then add your experience. Paste the link to the experience page, or a place ID or universe ID, and add an API key
(see below). The dashboard is at `http://<your-server>:8080/`.

The data (SQLite database with your statistics, settings and API keys) lives in the Docker volume
`roblox-stats-data`, so it survives updates and restarts.

### Updating

```bash
docker compose pull && docker compose up -d
```

To stay on one version, set `IMAGE_TAG` in `.env` to a release, e.g. `IMAGE_TAG=1.0` (see the
[releases](https://github.com/ehsahog/roblox-statistics-dashboard/releases) and [CHANGELOG.md](CHANGELOG.md)).

### Building from source

```bash
git clone https://github.com/ehsahog/roblox-statistics-dashboard.git
cd roblox-statistics-dashboard
docker compose -f docker-compose.yml -f docker-compose.build.yml up -d --build
```

### Backing up

The whole state is one SQLite file. To copy it out of the running container:

```bash
docker compose exec dashboard python -c "import sqlite3; s = sqlite3.connect('data/stats.db'); d = sqlite3.connect('data/backup.db'); s.backup(d); d.close()"
docker compose cp dashboard:/app/data/backup.db ./stats-backup.db
```

The backup contains your API keys in plain text – store it accordingly.

### Forgot the password?

```bash
docker compose exec dashboard python app.py --reset-password
```

This resets it to `admin` and logs everyone out. You will have to change it again at the next login.

## API keys

Live data works without a key. Everything else comes from the
[Open Cloud Analytics API](https://create.roblox.com/docs/cloud/reference/features/analytics) and needs a key:

1. Open [Creator Hub → Open Cloud → API Keys](https://create.roblox.com/dashboard/credentials). If a group owns
   the experience, switch to the group first. Then click **Create API Key**.
2. Under **Access Permissions**, add the API system **universe.analytics**, select one or more experiences and tick **read**.
3. Under **Security**, add your server's public IP address, or `0.0.0.0/0` to allow any address.
4. Save, copy the key and add it under **API keys** in `/admin`.

**One key can cover several experiences**, as long as they have the same owner (you, or the same group).
Experiences owned by different groups need one key each. When you add an experience you can pick a saved key,
paste a new one, or choose *Automatic* to let the dashboard try your saved keys. Use **Test key** to check a key.
If Roblox reports an expiry date, the test shows it.

## Configuration

Set these in a `.env` file next to `docker-compose.yml` (or as environment variables when running without Docker):

| Variable | Default | |
|---|---|---|
| `APP_PORT` | `8080` | Port on the host |
| `IMAGE_TAG` | `latest` | Image version to run, e.g. `1.0` |
| `LIVE_MIN` / `HOUR_MIN` / `DAY_MIN` | `2` / `15` / `60` | Minutes between fetches. Roblox daily data lags 1–3 days, so fetching it more often gains nothing. |
| `TZ` | `UTC` | Container time zone (only affects logs; the dashboard uses your browser's time zone) |
| `DATA_VOLUME` | `roblox-stats-data` | Name of the Docker volume holding the database |
| `UNIVERSE_ID`, `ROBLOX_API_KEY` | – | Optional: adds one experience (and its key) at first start, for scripted setups |
| `DB_PATH`, `PORT`, `DAY_BACK` | `data/stats.db`, `8080`, `35` | Mostly for running without Docker |

The browser reloads the live numbers every minute and the rest every 5 minutes.

Under **Dashboard boxes** for each experience in `/admin` you can switch off the charts and tiles you don't need.
The choice is per experience; a section with no boxes left is hidden.

On a phone you can add the dashboard to the home screen (Safari: Share → **Add to Home Screen**). It then opens
full screen like an app, with its own icon. The icons are drawn by `tools/make_icons.py` (needs Pillow).

## Security

- By default the **dashboard and the read-only `/api/*` endpoints are public**: anyone who can reach the port can
  see the statistics. Only `/admin` (experiences, keys, password) needs a login. Tick **Require login to view the
  dashboard** under *Dashboard access* in `/admin` to close it; tools such as Home Assistant can then use a
  **read token** (`Authorization: Bearer <token>`).
- API keys are stored **in plain text** in the SQLite database (`data/stats.db`, file mode 600). They are never sent
  to the browser; the UI only shows the last four characters. Protect the server and the Docker volume accordingly.
- Give keys only the `universe.analytics:read` permission, and preferably an IP restriction and an expiry date.
- There is no HTTPS. If you expose the dashboard outside your own network, put it behind a reverse proxy with TLS
  (Caddy, Nginx Proxy Manager, Traefik, a Cloudflare Tunnel…).
- In Docker the server runs as an unprivileged user (uid 1000); it starts as root only to hand the data folder to
  that user.
- Found a security problem? See [SECURITY.md](SECURITY.md).

## Funnels

The funnel section shows the funnels your experience logs with
[`AnalyticsService:LogOnboardingFunnelStepEvent`](https://create.roblox.com/docs/reference/engine/classes/AnalyticsService#LogOnboardingFunnelStepEvent)
or `LogFunnelStepEvent`, like the funnel view in Creator Hub. Funnels are found automatically and counted by
Roblox over the selected period.

## In-game economy

The economy section appears when your experience logs economy events with
[`AnalyticsService:LogEconomyEvent`](https://create.roblox.com/docs/reference/engine/classes/AnalyticsService#LogEconomyEvent).
The dashboard groups them by `itemSku` and by `customFields[Enum.AnalyticsCustomFieldKeys.CustomField01]`.
`type:id` works well as the SKU format, with the category in CustomField01:

```lua
AnalyticsService:LogEconomyEvent(player, Enum.AnalyticsEconomyFlowType.Sink, "Coins", price, balance,
    Enum.AnalyticsEconomyTransactionType.Shop.Name, "shop:sword",
    { [Enum.AnalyticsCustomFieldKeys.CustomField01.Name] = "Weapons" })
```

Under **Labels** for each experience in `/admin` you can give things readable names, one per line:

```
shop = Shop                    # "shop:sword" is shown as "Shop – sword"
shop:sword = Sword of Doom     # exact SKU
1234567890 = VIP (game pass)   # Robux product ID in the "Robux by product" table
00000000-0000-0000-0000-000000000000 = Autumn campaign   # Roblox Ads campaign or ad ID
```

## Home Assistant

No custom integration or MQTT is needed. Home Assistant's built-in
[RESTful integration](https://www.home-assistant.io/integrations/rest/) can poll `/api/summary` directly. Add this to
`configuration.yaml`, using your own host and universe ID (shown in `/admin`), and restart Home Assistant:

```yaml
rest:
  - resource: http://192.168.1.10:8080/api/summary?game=1234567890
    scan_interval: 120
    sensor:
      - name: "My Game playing now"
        unique_id: my_game_playing
        value_template: "{{ value_json.live.playing }}"
        unit_of_measurement: "players"
        state_class: measurement
      - name: "My Game visits"
        unique_id: my_game_visits
        value_template: "{{ value_json.live.visits }}"
        state_class: total_increasing
      - name: "My Game favorites"
        unique_id: my_game_favorites
        value_template: "{{ value_json.live.favorites }}"
      - name: "My Game peak last 24 h"
        unique_id: my_game_peak_24h
        value_template: "{{ value_json.peak_24h }}"
        unit_of_measurement: "players"
      - name: "My Game daily active users"
        unique_id: my_game_dau
        value_template: "{{ value_json.DailyActiveUsers.value }}"
        availability: "{{ value_json.DailyActiveUsers is not none }}"
      - name: "My Game revenue"
        unique_id: my_game_revenue
        value_template: "{{ value_json.DailyRevenue.value }}"
        availability: "{{ value_json.DailyRevenue is not none }}"
        unit_of_measurement: "Robux"
```

Add one `resource` block per experience. Without `?game=` you get the first experience in the list.

If the dashboard requires a login, create a read token under *Dashboard access* in `/admin`, put it in
`secrets.yaml` as `roblox_stats_auth: "Bearer <token>"` and add to each `resource` block:

```yaml
    headers:
      Authorization: !secret roblox_stats_auth
```

Example automation that sends a notification when someone starts playing:

```yaml
automation:
  - alias: "Someone is playing My Game"
    triggers:
      - trigger: numeric_state
        entity_id: sensor.my_game_playing_now
        above: 0
    actions:
      - action: notify.notify
        data:
          message: "{{ states('sensor.my_game_playing_now') }} playing My Game right now"
```

To show the whole dashboard in Home Assistant, add a **Webpage** card with the dashboard URL. Browsers block
`http://` pages inside an `https://` Home Assistant, so that needs HTTPS on the dashboard too.

`/api/summary` contains `live` (playing, visits, favorites, up, down), `visits_24h`, `peak_24h` and the
latest daily value of `UniqueUsersWithImpressions`, `ImpressionCVR`, `QualifiedEndToEndCVR`, `DailyActiveUsers`,
`Visits`, `AverageSessionLengthMinutes`, `AveragePlayTimeMinutesPerDAU`, `ForwardD1Retention`,
`ForwardD7Retention` and `DailyRevenue` (each as `{"time": "YYYY-MM-DD", "value": …}`, or `null` before any data).

## HTTP API

All read endpoints take `?game=<universe ID>` and default to the first experience.

| Endpoint | |
|---|---|
| `GET /api/games` | Experiences: universe, name, place ID, icon, whether it has a key |
| `GET /api/summary` | Short summary, see above |
| `GET /api/live?from=&to=&bucket=300` | Live samples (unix seconds) grouped per bucket: `ts`, `playing` (highest), `visits`, `visits_min` |
| `GET /api/metric?name=DailyActiveUsers&gran=OneDay&dim=Platform&from=&to=` | Stored metric rows (`val`, `time`, `value`); `days=30` instead of `from` |
| `GET /api/unique?name=UniqueUsersWithPlaySessions&dim=AcquisitionSource&from=&to=` | Unique players over whole UTC days, asked from Roblox and cached |
| `GET /api/funnels?from=&to=` | Funnel steps per funnel over the period: `step`, `name`, `users`, `step_rate`, `churn`, `overall` |
| `GET /api/status` | Last fetch times and metrics that failed |
| `GET /healthz` | `{"ok": true}` – used by the Docker health check, never needs a login |

When the dashboard requires a login, the read endpoints need the admin session or `Authorization: Bearer <read token>`.

## Running without Docker

Python 3.10 or newer, nothing to install:

```bash
python app.py
```

Then open `http://localhost:8080/admin`.

`tools/query.py` queries the Analytics API directly, which is handy for trying out metrics:

```bash
ROBLOX_API_KEY=... python tools/query.py <universe ID> 14 DailyActiveUsers Visits
```

## Contributing

Issues and pull requests are welcome; please open pull requests against the `dev` branch. `main` only holds
released versions, and each release tag publishes the Docker image. The app stays one Python file with the standard library only, so it runs
anywhere without installing anything; please keep it that way. Try new Analytics queries with `tools/query.py`
before adding them to `app.py`.

## License

[MIT](LICENSE)
