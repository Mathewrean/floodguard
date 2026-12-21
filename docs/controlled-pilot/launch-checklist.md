# Pilot launch checklist

- Verify isolated startup, real spatial migrations, map geometry and forecast URL/shape contracts.
- Test provider outage and incomplete data; show unavailable and keep automatic alert delivery disabled.
- Test manual dry run and notification adapters with synthetic recipients; confirm retries, deduplication, callback verification and delivery receipts separately.
- Backtest against observed flood and non-flood days in the pilot basin, compare a simple gauge threshold, and log lead time, misses, false alerts and data uptime.
- Confirm authority sign-off, local action wording, SMS reach and recovery drills. Link rollback and incident runbooks.

No forecast skill, public alert readiness, recipient delivery, cost savings or lives saved are claimed by passing laboratory tests.


## Review checkpoint

| Check | Evidence/status |
| --- | --- |
| Kenya rainfall | Live Open-Meteo response supplied data for 47 representative points. Unit tests cover missing, partial, stale and failed refreshes. |
| Geographic workflow | PostGIS tests cover a route crossing a polygon between vertices, shared road alternatives, uncovered areas, GPS accuracy at a boundary and no provider configured. Road responses were simulated in tests, not on the live map. |
| Phone and road provider | Browser check passed at 390 px with a mocked map, GPS and provider response. Real phone GPS and GraphHopper service still need verification. |
| Alerts | Preview, recipient scoping and provider failover exercised with synthetic data. No real notifications sent. Live sender/receipt verification and authority-approved drills remain outstanding. |
| Forecast skill | Not validated against real flood outcomes. Neither data availability nor successful software tests establish warning accuracy. |
