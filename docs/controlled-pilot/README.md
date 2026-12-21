# Controlled FloodGuard pilot

The production branch is unchanged. This review uses an experimental river-discharge index and weather outlook, not a calibrated inundation probability or an official warning service.

## Start safely
Run a disposable PostGIS database and Redis on loopback. Configure the existing `DB_*`, `REDIS_URL`, `SECRET_KEY` and `ALLOWED_HOSTS` settings, create the local `logs/` directory, then run `python manage.py migrate` and `python manage.py runserver 127.0.0.1:8000`. Use fresh pilot admin credentials and explicitly entered zone geometry; never run against a production database. Map: `/gis/`. Do not launch a worker using production settings.

- `python -m unittest tests.unit.test_forecast_feed_contract tests.unit.test_ai_advisory -v`
- `PYTEST_DISABLE_PLUGIN_AUTOLOAD=1 python -m pytest --noconftest -o addopts='' -q tests/unit/test_email_transport.py`
- `python manage.py test tests.integration.test_native_warning_flow --noinput`

## Pilot transports
Keep `FLOODGUARD_EXTERNAL_ALERTS_ENABLED=False` and `FLOODGUARD_AUTOMATIC_ALERTS_ENABLED=False` for routine development. The alert endpoint defaults to preview, limits candidates to active opted-in profiles with recent coordinates inside the zone, and does not create a provider delivery receipt. With explicit operator approval, use one verified test inbox on an isolated instance.

- SMS: `FLOODGUARD_SMS_SANDBOX=True`, Africa's Talking username `sandbox`, and a sandbox-only key. Messages reach its simulator, not a handset. Never treat API acceptance as handset receipt.
- Email: `FLOODGUARD_EMAIL_TRANSPORT=resend`, a send-only `RESEND_API_KEY` from the account owner, and an authorized `DEFAULT_FROM_EMAIL`. Keep SMTP failover off unless a separately verified transport is configured. Ambiguous sends do not fail over; a timeout may happen after provider acceptance.
- AI: disabled by default. With owner-supplied model identifiers and keys, only operators can request optional wording based on aggregate zone counts. Gemini then Groq are tried when configured; public risk data, in-app map and alerts do not depend on either. Keep raw location, identities and messages out of model prompts.

## Expansion criteria
Prove the full data-to-warning cycle in one basin with authority-reviewed thresholds. Measure lead time, false alarms, missed events, delivery latency, uptime and cost per household reached in drills. Publish limitations and use official alerts as the authority. Do not infer worldwide local accuracy from a global weather feed.

[Security](security-rules.md) · [Access](login-access.md) · [Data](data-rules.md) · [Threat map](threat-map.md) · [Launch checklist](launch-checklist.md)
