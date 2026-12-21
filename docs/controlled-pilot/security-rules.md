# Security rules

Validate finite nonnegative provider values and UTC timestamps. Never replace missing weather or discharge with zero. Limit HTTP waits and retain typed errors. Keep notification and AI credentials in environment settings, out of Git and logs. Use a dedicated test database and deny notification egress during tests. The legacy destructive seed command is disabled; it must not be used to reset a live database.

Official advisories: fetch only the fixed WMO-listed KMD feed and matching KMD
CAP document URLs via HTTPS, without redirects, credentials, or resident data.
Bound the payload and record count, reject DTD/entities, escape output in the
template, and expose no instructions from the feed as executable actions.
