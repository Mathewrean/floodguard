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

## Workflow checks after the Android pilot

- In the private phone test, Android reported a best estimated fix of ±11 m and displayed Bondo as the nearest indexed place. This did not achieve ±10 m, establish an exact address, or exercise the flood coverage backend. No handset coordinates are retained here.
- Report submission and responder review were verified on disposable PostGIS: expected fields persisted, invalid locations/images did not create reports, other residents could not access case details, and the authorized team could verify a report. Creating this field requires the `core.0020_incident_report_depth` database migration before deployment. No production migration has been run.
- ASGI checks cover map events, an operator-only incident stream, and rejected cross-origin socket connections. Start the pilot with an ASGI server, e.g. `uvicorn floodguard.asgi:application --host 127.0.0.1 --port 8192 --no-access-log`, rather than the HTTP-only Django development server. Use explicit allowed hosts in a hosted deployment.
- Offline app checks ensure private or live risk API responses are not served from the service-worker cache. Offline map navigation displays a current-data-unavailable notice.
- Internal responder messages and delivery records are restricted; publicly logged notices do not reveal message bodies, provider IDs or recipients. External responder SMS is off unless both the external transport and `FLOODGUARD_REPORT_NOTIFICATIONS_ENABLED` are enabled, and requires verified opt-in phone numbers. SMS does not contain exact reported coordinates.
- Pending before any public warning operation: compare forecast quality against observed flood events, validate real road-provider alternatives, test provider receipts with approved recipients, and run an authorized field drill. Keep automatic warning dispatch off.

Alert outcomes have one meaning: **provider accepted**, **rejected**, or **send unconfirmed**. A queued dashboard request is not a provider acceptance. When an operator enables both channels, SMS is preferred and email is attempted only after a definite SMS rejection. Timeouts after a request can have reached the provider; retain the duplicate lock, show the send as unconfirmed, and reconcile before retrying. A live delivery receipt and confirmation on the approved phone are still required for a handset trial. [Africa's Talking distinguishes acceptance from delivery](https://help.africastalking.com/en/articles/16150386-messaging-error-codes).

Official KMD CAP mirror launch gate: test that expiry, cancellation, unavailable
source, and current official instructions render correctly and separately from
FloodGuard forecasts. Manual source refresh is read-only; verify periodic worker
uptime before relying on it as an operational mirror.

### Kenya field verification status, 21 December 2026
- Actual KMD CAP: five public source documents parsed; no current advisories
  found among those records. The newest feed item was issued 24 October.
  This tests source access and expiry, not whether all warnings are published
  there or whether conditions are safe.
- Native Django/PostGIS: 53 tests passed, including resident map and advisory
  expiry/cancellation, report validation/authorization, and alert review.
  Three browser-logic suites passed (GPS handling, map state, offline safety).
  The broader legacy pytest suite did not pass. It must not be represented as
  part of the native pass.
- Live release blockers: obtain observed, timestamped river levels and
  independent event records (including known non-flood periods); replay
  as-issued forecasts at 24/48/72h. Report missed events, false alarms,
  lead times and missing observations separately for river, urban drainage
  and lakeshore floods. Do not use forecast data as ground truth.
- Independently check road status with local authorities. Road-provider
  geometry cannot establish passability. Confirm any SMS drill on one
  approved handset and in provider delivery logs, and record elapsed time.
  A network acceptance response alone does not pass the drill.
- Run in shadow mode first: no automated public notices. A county partner
  must approve thresholds, message wording and fallback contact procedures
  before testing operational public warnings.
