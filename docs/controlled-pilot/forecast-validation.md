# Validate accuracy before issuing warnings

## Start with one place and one kind of flood

Use the Lower Nyando near Ahero for a river-overflow pilot. Keep Lake Victoria shoreline/backwater and Nairobi's fast drainage flooding as separate evaluation tracks. They need different observations, warning thresholds and time resolution. GloFAS predicts river discharge; it doesn't locate flooded streets or certify routes.

- Kenya News Agency confirms [Ahero flooding on 5 May 2024](https://www.kenyanews.go.ke/over-600-people-marooned-as-floods-wreak-havoc-in-kisumu/) and [bridge disruption on 6 May](https://www.kenyanews.go.ke/ahero-bridge-marooned-disrupting-movement/). These establish impact dates, not a precise onset or dry days.
- The [JICA Nyando report](https://openjicareport.jica.go.jp/pdf/11945144_02.pdf#page=4) identifies the Ahero-area 1GD03 gauge. Obtain timestamped gauge level/discharge, quality flags and its local flood-warning threshold from the data custodian; no 2024 gauge series was verified here.
- [UNOSAT's 8 August 2024 image](https://unosat.org/products/3909) is evidence of mapped Lake Victoria shoreline flooding, not a river gauge, a full daily series, or an onset timestamp. Use imagery only for the dates/scope it actually observes.
- [Archived GloFAS forecasts](https://ewds.climate.copernicus.eu/datasets/cems-glofas-forecast?tab=overview) provide operational issue timestamps in the target period. The [download](https://ewds.climate.copernicus.eu/datasets/cems-glofas-forecast?tab=download) requires an account and licence acceptance. Do not substitute reanalysis or a present-day retrospective model run for information available at the time.

## Compare against a simple rule

1. Align forecasts to the correct river reach, not simply the geographically nearest grid cell. Record source model, issue date and forecast lead. Pair them with observations and confirmed impacts.
2. Lock a local threshold on earlier events and compare it with FloodGuard's score on later events or seasons. Strong first baselines are a fixed gauge threshold or an already-issued discharge forecast exceeding a local threshold. On held-out dates, compare 24-, 48- and 72-hour scores separately. Never use rainfall totals, gauge values or event knowledge from after the issue time as inputs.
3. Measure missed floods, false alarms, precision and recall on the same paired dates, with data availability and both flood and verified non-flood counts. After onset times are documented, measure warning lead time per event. Use sensor failures as availability checks, not negative examples.
4. After backtesting, run in shadow mode. Operators see what the system would have said but the public receives nothing. Inspect each consequential miss and false alarm before deciding whether an ensemble probability, antecedent rainfall, soil wetness or better basin thresholds actually help. Do not use generative AI for scoring.

## Run the scorer

- Observations CSV: `basin,target_utc,label,source`; labels are `flood`, `no_flood` or `unknown`, and known labels must have a traceable source.
- Already-issued forecasts CSV: `basin,issued_utc,target_utc,floodguard_score,baseline_score,source`; both scores normalized to [0,1], or encode a fixed baseline’s warning decision as 0/1. Keep missing values blank rather than assigning zero.
- Use explicit UTC timestamps. Freeze thresholds before reading held-out results. The scorer compares one exact issue-to-target lead; it does not estimate hour-of-onset lead time from daily labels.

```sh
python3 scripts/flood_backtest.py observations.csv issued_forecasts.csv \
  --holdout-start 2024-05-01T00:00:00Z --hours 24 --threshold 0.70 --baseline-threshold 0.50
```

The command above is an input format example, not a recommended operational threshold or a computed accuracy result. The scorer returns `not_scored` without a matched observation and forecast, and `one_sided_evidence` without both flood and non-flood observations. It does not print an empty metric block that could be mistaken for results. Automated tests cover leakage, missing-data rules, and this output distinction. Observed accuracy remains unverified until matched real inputs are available.
