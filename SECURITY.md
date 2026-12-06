# Security

Please report security problems privately, using GitHub's
[private vulnerability reporting](https://github.com/ehsahog/roblox-statistics-dashboard/security/advisories/new)
for this repository, not in a public issue. Include what an attacker can do and how to reproduce it. You will get an
answer within a week.

Things that matter most here:

- Open Cloud API keys must never leave the server (no endpoint returns them; the UI only shows the last four
  characters).
- `/admin` and everything under `/api/admin/` must need the admin session and a changed default password.
- Text from Roblox (experience names, SKUs, labels) must be escaped before it reaches the page.

The default setup is described under *Security* in the [README](README.md): the dashboard is public unless
*Require login* is on, keys are stored in plain text in the database, and there is no HTTPS without a reverse proxy.
