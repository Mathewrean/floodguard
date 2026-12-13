# Nanyuki streamflow benchmark (research only)

This is an offline evaluation of **hourly gauge-derived discharge in m³/s**, at 6, 12 and 24 hours ahead. It is **not** a classifier for actual floods or flood extent and does not replace the project's legacy risk-score pickle, which has no published training data or benchmark in this repository. Nothing in this experiment is wired to the API, alerting or production.

## Data and attribution

Willard, L. et al. (2026), *A multi-domain field dataset to evaluate agricultural impacts at the edge of a Kenyan savanna*, HydroShare, [doi:10.4211/hs.99080b48206e4b2c82e716516d463a61](https://doi.org/10.4211/hs.99080b48206e4b2c82e716516d463a61), licensed [CC BY 4.0](https://creativecommons.org/licenses/by/4.0/). This analysis aggregates and filters the provider's Level 2 five-minute discharge series of the Nanyuki River watershed, Upper Ewaso Ng’iro basin, Kenya (2021–2024). Discharge was estimated from field stage using site rating curves. The six source files are not distributed in this repository.

Use only final values (flag 1) and documented zero flows (flag 10). Reject estimated/interpolated/cross-gauge-imputed values (flag 2), out-of-calibration-range extrapolation (flag 4), questionable observations and missing values. All 12 five-minute values must pass for an hourly mean; no new imputation is applied. Excluding extrapolated values likely underrepresents extreme flows.

## Backtest design

- Data is localized to East Africa time and each hourly mean is available only at the end of its hour.
- Fit on four gauges (CA02, CA03, CA05, CA06) whose training labels precede 2023-01-01. Use January–June 2023 on those gauges to select the Ridge penalty by station-balanced MAE. Exclude any training or validation target that crosses its upper cutoff.
- Evaluate once on July 2023 onward, separately for previously seen gauges and for two entirely held-out gauges (CA04 and CA07). Those sites are in the same watershed, so this is **not** a test of generalization to a new watershed. State-of-gauge history is available to both methods at prediction time.
- Compare Ridge with the latest available hourly discharge carried forward (persistence). Ridge uses only lagged discharge and trailing means, with training-only scaling. Report MAE, RMSE and Nash–Sutcliffe efficiency (NSE), overall and by gauge. Metrics are pooled by sample unless stated otherwise.
- No weather forecasts, operational data latency, rating curve uncertainty propagation, flash-flood classification or emergency alerting have been validated. A retrospective rating-curve product is not equivalent to real-time raw sensor input.

## Verified result

The [run report](nanyuki_discharge_results/report.json) records input checksums, sample counts, validation scores and per-site metrics. The [offline coefficients](nanyuki_discharge_results/ridge_model.json) are retained for reproduction only. Two runs on the same machine produced byte-identical JSON.

| Lead time | Held-out windows | Persistence MAE (m³/s) | Ridge MAE (m³/s) | Pooled MAE reduction |
|---|---:|---:|---:|---:|
| +6 hours | 3,809 | 0.2017 | 0.1845 | 8.5% |
| +12 hours | 3,759 | 0.3100 | 0.2769 | 10.7% |
| +24 hours | 3,684 | 0.3957 | 0.3488 | 11.9% |

The pooled gain was driven by Doldol, which contributed most test windows. At the other held-out gauge, Likii, Ridge had 6.5% to 14.4% higher MAE than persistence across the three lead times. Neighboring forecast windows overlap, so the window counts are not independent sample sizes. These results do not support replacing the existing risk scoring or using the model for alerts. The next experiment should test more independent catchments and compare errors during separately verified high-flow events.

## Reproduce

Create a new environment and obtain the six named CSVs from the cited HydroShare resource at
`Hydrology_Field_Observations/Streamflow/Streamflow_Data/Streamflow_L2/5min_L2/`.
Keep them outside the repo; about 122 MiB total. The filenames begin with
`CA02_Timau2`, `CA03_StormsBridge`, `CA04_Likii`, `CA05_Mukima`,
`CA06_Juakali`, and `CA07_Doldol`, and end in `_discharge_L2_5min.csv`.
Compare input SHA-256 values with the generated report to identify the exact release bytes.

```bash
python3 -m venv /tmp/floodguard-benchmark-venv
/tmp/floodguard-benchmark-venv/bin/python -m pip install 'numpy==2.4.6' 'pandas==2.3.3'
OPENBLAS_NUM_THREADS=1 OMP_NUM_THREADS=1 \
  /tmp/floodguard-benchmark-venv/bin/python scripts/benchmark_nanyuki_discharge.py \
  --data-dir /absolute/path/to/source-csvs --output-dir /tmp/nanyuki-results
/tmp/floodguard-benchmark-venv/bin/python -m unittest discover \
  -s tests/unit -p test_nanyuki_benchmark.py -v
```

The benchmark writes `report.json` and `ridge_model.json` to a new output directory.
The model file is plain JSON with coefficients, intercept, and scales per horizon. It contains no pickle, does not execute code on read, and is **not** an input to FloodGuard inference.
