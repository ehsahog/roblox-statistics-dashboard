# Changelog

## 1.0.0 – 2026-12-07

First public release.

- Several experiences, managed with their Open Cloud API keys under `/admin`; a key can cover several experiences.
- Live numbers every 2 minutes without a key: players online, visits, favorites, likes.
- Open Cloud Analytics: impressions → clicks → plays, daily active users, platforms, new vs. returning, play time,
  retention, revenue, age groups, thumbnails, Robux per product.
- Period picker for the whole page: 24 hours, 7, 30 or 90 days, or custom dates. Unique players and funnels are
  counted by Roblox over the selected period.
- Road to all ages: an estimate of Creator Hub's "highly engaged players".
- Roblox Ads spend, impressions and clicks per campaign and ad, and players per acquisition source.
- Players by country on a zoomable world map.
- Funnels, in-game economy and stability (crashes and memory per operating system).
- Optional login for the dashboard, with a read token for Home Assistant and other tools.
- Docker image for amd64 and arm64 on GitHub Container Registry, running as an unprivileged user.
