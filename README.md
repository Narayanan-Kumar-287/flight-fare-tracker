# Flight fare tracker

Watches Google Flights fares (via SerpApi) for Delhi (DEL) → Kozhikode (CCJ) / Kochi (COK)
and sends a phone notification (ntfy) when a fare drops.

- **Checks** run in GitHub Actions ([`check.yml`](.github/workflows/check.yml)), with each date looked up once a day
  and on demand ("Run workflow"). A quota saver keeps usage within the SerpApi free plan.
- **Dashboard**: `docs/` is served by GitHub Pages: current fares, price history and a Track now button.
  On a phone, open it and choose *Add to Home screen*.
- **Keys** live in repository secrets: `SERPAPI_KEY`, `NTFY_TOPIC`, and optionally `NTFY_TOKEN`
  and `GMAIL_ADDRESS` (for email copies via ntfy).

Trip settings (dates, airports, minimum drop) are in the `env:` block of the workflow.
