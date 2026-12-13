#!/usr/bin/env python3
"""Train an offline, research-only hourly discharge forecast benchmark."""
import argparse
import hashlib
import json
from pathlib import Path
import platform

import numpy as np
import pandas as pd

SOURCE = "https://doi.org/10.4211/hs.99080b48206e4b2c82e716516d463a61"
TZ = "Africa/Nairobi"
TRAIN_END = pd.Timestamp("2023-01-01", tz=TZ)
TEST_BEGIN = pd.Timestamp("2023-07-01", tz=TZ)
TRAIN_STATIONS = ("CA02_Timau2", "CA03_StormsBridge", "CA05_Mukima", "CA06_Juakali")
HELD_OUT_STATIONS = ("CA04_Likii", "CA07_Doldol")
ACCEPTED_FLAGS = (1, 10)  # final observations and documented zero-flow conditions
LAGS = (0, 1, 3, 6, 12, 24)
WINDOWS = (3, 6, 24)
HORIZONS = (6, 12, 24)
ALPHAS = (0.1, 1.0, 10.0, 100.0, 1000.0)
FEATURES = [f"log_q_lag_{lag}h" for lag in LAGS] + [
    f"log_mean_q_{window}h" for window in WINDOWS
]


def complete_hours(rows):
    """Exclude gaps/quality flags, and timestamp each completed hour at its end."""
    time = pd.to_datetime(rows["datetime"], errors="raise")
    time = time.dt.tz_localize(TZ) if time.dt.tz is None else time.dt.tz_convert(TZ)
    if time.duplicated().any():
        raise ValueError("duplicate five-minute observation timestamps")
    if ((time.dt.minute % 5 != 0) | (time.dt.second != 0) | time.isna()).any():
        raise ValueError("timestamps were not on the five-minute grid")
    q = pd.to_numeric(rows["discharge_m3s"], errors="coerce")
    allowed = rows["qaqc_flag"].isin(ACCEPTED_FLAGS) & np.isfinite(q) & (q >= 0)
    observed = pd.Series(q.where(allowed).to_numpy(), index=time).sort_index()
    hourly = observed.resample("h", label="right", closed="left").agg(["mean", "count"])
    return hourly["mean"].where(hourly["count"] == 12)


def examples_for(hourly, station, horizon):
    if horizon not in HORIZONS:
        raise ValueError("unsupported forecast horizon")
    if hourly.empty:
        return pd.DataFrame(columns=[*FEATURES, "origin", "valid_at", "current", "target", "station"])
    # Reindex rather than shift sparse observations: every shift is a wall-clock hour.
    grid = hourly.reindex(pd.date_range(hourly.index.min(), hourly.index.max(), freq="h"))
    x = pd.DataFrame(index=grid.index)
    for lag in LAGS:
        x[f"log_q_lag_{lag}h"] = np.log1p(grid.shift(lag))
    for window in WINDOWS:
        x[f"log_mean_q_{window}h"] = np.log1p(grid.rolling(window, min_periods=window).mean())
    x["origin"] = x.index
    x["valid_at"] = x.index + pd.Timedelta(hours=horizon)
    x["station"] = station
    x["current"] = grid
    x["target"] = grid.shift(-horizon)
    return x.dropna(subset=[*FEATURES, "current", "target"])


def partitions(rows):
    known = rows["station"].isin(TRAIN_STATIONS)
    held_out = rows["station"].isin(HELD_OUT_STATIONS)
    return {
        "train": rows[known & (rows["valid_at"] < TRAIN_END)],
        "validation": rows[
            known & (rows["origin"] >= TRAIN_END) & (rows["valid_at"] < TEST_BEGIN)
        ],
        "later_seen_gauges": rows[known & (rows["origin"] >= TEST_BEGIN)],
        "later_held_out_gauges": rows[held_out & (rows["origin"] >= TEST_BEGIN)],
    }


def fit_ridge(rows, alpha):
    x = rows[FEATURES].to_numpy()
    mu, sigma = x.mean(axis=0), x.std(axis=0)
    sigma = np.where(sigma > 0, sigma, 1)
    z = (x - mu) / sigma
    y = np.log1p(rows["target"].to_numpy())
    intercept = y.mean()
    coef = np.linalg.solve(z.T @ z + alpha * np.eye(z.shape[1]), z.T @ (y - intercept))
    return {
        "alpha": alpha, "feature_mean": mu.tolist(), "feature_scale": sigma.tolist(),
        "coefficients": coef.tolist(), "intercept": float(intercept),
    }


def predict(model, rows):
    z = (rows[FEATURES].to_numpy() - model["feature_mean"]) / model["feature_scale"]
    return np.maximum(0, np.expm1(z @ model["coefficients"] + model["intercept"]))


def measure(actual, pred):
    residual = actual - pred
    squared = residual**2
    normalizer = ((actual - actual.mean()) ** 2).sum()
    return {
        "mae_m3s": float(np.abs(residual).mean()),
        "rmse_m3s": float(np.sqrt(squared.mean())),
        "nse": float(1 - squared.sum() / normalizer) if normalizer > 0 else None,
    }


def evaluate(rows, model):
    def aggregate(group):
        actual = group["target"].to_numpy()
        baseline = measure(actual, group["current"].to_numpy())
        ridge = measure(actual, predict(model, group))
        return {
            "samples": len(group), "persistence": baseline, "ridge": ridge,
            "ridge_mae_skill_vs_persistence": (
                1 - ridge["mae_m3s"] / baseline["mae_m3s"] if baseline["mae_m3s"] > 0 else None
            ),
        }

    score = aggregate(rows)
    score["per_station"] = {str(g): aggregate(rows_g) for g, rows_g in rows.groupby("station")}
    return score


def sha256(path):
    with path.open("rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--data-dir", type=Path, required=True, help="Directory with six source CSVs")
    parser.add_argument("--output-dir", type=Path, required=True, help="New directory for result JSON")
    args = parser.parse_args()

    hourly, provenance = {}, {}
    for site in TRAIN_STATIONS + HELD_OUT_STATIONS:
        source_file = args.data_dir / f"{site}_discharge_L2_5min.csv"
        digest = sha256(source_file)
        rows = pd.read_csv(source_file, usecols=["datetime", "qaqc_flag", "discharge_m3s"])
        hourly[site] = complete_hours(rows)
        provenance[site] = {
            "file": source_file.name, "sha256": digest, "input_rows": len(rows),
            "complete_eligible_hours": int(hourly[site].count()),
        }

    report = {
        "source_doi": SOURCE, "source_license": "CC BY 4.0", "timezone": TZ,
        "training_target": "future hourly gauge-derived discharge (m3/s), not flood occurrence",
        "version": {"python": platform.python_version(), "pandas": pd.__version__, "numpy": np.__version__},
        "data": provenance, "split": {
            "train_valid_at_exclusive_end": TRAIN_END.isoformat(),
            "test_origin_inclusive_start": TEST_BEGIN.isoformat(),
            "train_stations": TRAIN_STATIONS, "held_out_stations": HELD_OUT_STATIONS,
        },
        "horizons": {},
    }
    model_file = {"features": FEATURES, "target_transform": "log1p", "horizons": {}}
    for h in HORIZONS:
        parts = partitions(pd.concat([examples_for(q, site, h) for site, q in hourly.items()]))
        if any(p.empty for p in parts.values()):
            raise ValueError(f"horizon {h}: missing one or more partitions")
        tr, val = parts["train"], parts["validation"]
        scores = []
        for alpha in ALPHAS:
            model = fit_ridge(tr, alpha)
            val_abs_err = np.abs(val["target"] - predict(model, val))
            # Give stations equal weight during model selection.
            val_mae = val_abs_err.groupby(val["station"]).mean().mean()
            scores.append((float(val_mae), alpha, model))
        _, _, model = min(scores, key=lambda item: (item[0], item[1]))
        model_file["horizons"][h] = model
        report["horizons"][h] = {
            "trained_samples": len(tr), "selected_alpha": model["alpha"],
            "validation_station_balanced_mae_grid": {a: s for s, a, _ in scores},
            "results": {k: evaluate(p, model) for k, p in parts.items() if k != "train"},
        }

    args.output_dir.mkdir(parents=True, exist_ok=False)
    for name, obj in [("report.json", report), ("ridge_model.json", model_file)]:
        (args.output_dir / name).write_text(json.dumps(obj, indent=2, allow_nan=False) + "\n")
    print(f"Saved research-only results in {args.output_dir}")


if __name__ == "__main__":
    main()
