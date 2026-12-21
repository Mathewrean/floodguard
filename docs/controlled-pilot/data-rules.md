# Data rules

The outlook uses gridded weather and modeled daily river discharge. Neither is a measured water level. Store UTC provider timestamps; show unknown when forecasts are incomplete. Precise user locations, contact details and incidents can be sensitive; use synthetic test data, limit access, and define retention and deletion before a pilot. Verify Kenyan privacy requirements and local rules in each launch area.

The map checks browser location automatically once per page load only when the browser already reports permission as granted and no explicit map view was selected. Otherwise use the location button or select a place. The precise fix is sent only to the local coverage endpoint as a POST and is not written to a user profile or browser storage by this feature. It is not sent to the optional AI provider or subscribed to alerts.

Manual GPS refinement requests fresh, high-accuracy samples for up to 18 seconds, keeps the best estimated fix, and stops early at ±10 m or better. It cannot promise that target. Settlement lookup happens on-device from a single static, rounded-coordinate GeoNames Kenya populated-places extract (downloaded 21 December 2026; [source](https://download.geonames.org/export/dump/KE.zip), [CC BY 4.0](https://creativecommons.org/licenses/by/4.0/)). FloodGuard filtered the extract to populated places and removed unused fields. Names are proximity hints, not exact addresses, ward boundaries, or safety assessments. No device coordinates are used to request the place index.

The Kenya Monitoring fragment and place search require an admin role and are marked no-store. The gauge section shows only accepted provenance labels from verified Kenya station records; raw reading metadata is excluded from the public readings response. Town search uses the existing local public place index and does not send query text or coordinates to another service. Forecast refreshes operate on the predefined public reference coordinates; viewing or searching the monitoring panel does not trigger a live provider call.

The KMD snapshot stores only public CAP advisory fields and retrieval time in
shared cache for up to one hour. No precise location, recipient, account data,
or raw CAP polygons are stored or sent to the provider by this feature.
