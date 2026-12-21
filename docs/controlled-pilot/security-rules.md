# Security rules

Validate finite nonnegative provider values and UTC timestamps. Never replace missing weather or discharge with zero. Limit HTTP waits and retain typed errors. Keep notification and AI credentials in environment settings, out of Git and logs. Use a dedicated test database and deny notification egress during tests. The legacy destructive seed command is disabled; it must not be used to reset a live database.
