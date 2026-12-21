# Kenya-wide flood screening and validation

FloodGuard has two separate nationwide screens. The county view reads **one rainfall forecast point for each of the 47 counties**. The basin view covers **all six Kenya Water Resources Authority basin areas**, each with two published river-reference locations. These are forecast samples, not complete county or river-network coverage. A county can intersect more than one water basin.

| WRA basin | Model reference reaches | Independent verification target |
| --- | --- | --- |
| Lake Victoria North | Nzoia at Rwambwa and Mumias | [Nzoia/Yala floods in Siaya, reported 12 May 2024](https://www.kenyanews.go.ke/county-government-distributes-relief-food-to-flood-victims/) |
| Lake Victoria South | Nyando and Sondu | [Ahero flooding, reported 5 May 2024](https://www.kenyanews.go.ke/over-600-people-marooned-as-floods-wreak-havoc-in-kisumu/); assess lakeshore flooding separately |
| Rift Valley | Turkwel at Lodwar and lower Kerio | [Flood impacts in Lodwar, reported 14 May 2024](https://www.kenyanews.go.ke/sigh-of-relief-for-lodwar-residents-as-boreholes-are-repaired/) |
| Athi | Lower Nairobi River and Athi at Kibwezi Bridge | [Nairobi river floods, reported 1 May 2024](https://www.kenyanews.go.ke/state-to-resettle-nairobians-displaced-by-floods/); report site and modelling reference may differ |
| Tana | Tana at Garissa and Garsen | [Tana overflow around Garissa, reported 29 April 2024](https://www.kenyanews.go.ke/floods-continue-to-wreak-havoc-in-garissa/) |
| Ewaso Ng’iro North | Upper Ewaso Ng’iro and Archer’s Post | [Ewaso Ng’iro overflow impacts at Merti, reported 24 May 2024](https://www.kenyanews.go.ke/floods-in-isiolo-7-schools-yet-to-open/); Merti is downstream of Archer’s Post, not the same reference |

Reference coordinates and sources are in `core/data_sources/kenya_basin_points.json`. [WRA basin areas](https://wra.go.ke/basin-areas-2/) establish basin names, not catchment boundary polygons for this release. Model coordinates may differ from the published reference points. Validate the model's river and upstream area match against gauge metadata before deriving warning thresholds. Values are daily means in m³/s, not water depths, instantaneous flow or measured observations.

## Keeping live screening and warning accuracy separate

- Enable `FLOODGUARD_BASIN_SCREENING_ENABLED` in the pilot worker/beat only after checking provider terms and quota. One scheduled batch every two hours; the public endpoint reads cache and cannot trigger a provider request or send alerts. Missing or displaced grid points show unavailable. Last-good values after a failed refresh are labelled stale.
- For each basin separately, use gauge observations, satellite flood extents or documented impacts that actually cover its test location. Agency report dates support investigation, not exact event-onset or non-flood labels. Keep unknown observations unscored. Use the same verification metrics and held-out date rules in [forecast validation](forecast-validation.md).
- For **rapid urban and drainage flooding**, use sub-daily rain and observed local impacts, starting with documented Nairobi locations and expanding using verified incident data across Kenyan towns. A national daily river grid cannot validate street-level inundation. For **lakeshores and coastal flooding**, use local water-level and tide/shoreline observations where relevant rather than extrapolating from a distant discharge point.
- Public warnings, evacuation advice, road safety and delivery receipts require independent operational verification. The national screens do not change alert eligibility.

## Admin: Kenya Monitoring

Open **Admin → Kenya Monitoring** for one read-only view of the latest saved county rainfall, two river reference points per basin, and up to 50 verified Kenya gauge records saved in the last seven days. Forecast timestamps show when FloodGuard fetched the data, not when a gauge was observed. A gauge row requires a verified gauge source, Kenya country code and station ID; its observation timestamp is shown only if the feed provided it. No verified record is displayed as a gap, not a zero reading. The forecast sections are snapshots, not a permanent history archive.

Operators can search the offline-backed public GeoNames place index for a town, village or neighbourhood. Duplicate names remain separate, and a result opens its reference point on the map to check available coverage. This does not imply a gauge, a forecast or a ward boundary at the place. Official mapped wards and local gauges remain separate integration work.

The operator can move from Monitoring to existing Alerts records, but the new tab has no alert dispatch or provider-refresh controls. “Reload snapshot” is a cache read. No place lookups, model values or historical incidents automatically trigger alerts. Keep real alert settings off until a verified event and delivery workflow is approved.
