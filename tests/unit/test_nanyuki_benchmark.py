import unittest

import numpy as np
import pandas as pd

from scripts import benchmark_nanyuki_discharge as benchmark


class NanyukiBenchmarkTests(unittest.TestCase):
    def test_hours_reject_flagged_estimates_and_use_hour_end(self):
        timestamps = pd.date_range("2022-01-01", periods=24, freq="5min")
        rows = pd.DataFrame({"datetime": timestamps, "qaqc_flag": 1, "discharge_m3s": 2.0})
        # One estimated reading invalidates the entire hour, not just its sample.
        rows.loc[11, "qaqc_flag"] = 2
        rows.loc[23, "qaqc_flag"] = 10
        rows.loc[23, "discharge_m3s"] = 0
        result = benchmark.complete_hours(rows)
        self.assertEqual(result.index[0], pd.Timestamp("2022-01-01 01:00", tz=benchmark.TZ))
        self.assertTrue(np.isnan(result.iloc[0]))
        self.assertAlmostEqual(result.iloc[1], 22 / 12)

    def test_future_measurement_cannot_change_origin_features(self):
        idx = pd.date_range("2022-01-01", periods=50, freq="h", tz=benchmark.TZ)
        q = pd.Series(np.arange(len(idx), dtype=float), index=idx)
        before = benchmark.examples_for(q, "CA02_Timau2", 6)
        q.loc[idx[32]] = 900
        after = benchmark.examples_for(q, "CA02_Timau2", 6)
        origin = idx[26]
        pd.testing.assert_series_equal(
            before.loc[origin, benchmark.FEATURES], after.loc[origin, benchmark.FEATURES]
        )
        self.assertNotEqual(before.loc[origin, "target"], after.loc[origin, "target"])

    def test_partition_keeps_labels_and_test_gauge_out_of_training(self):
        t0 = benchmark.TRAIN_END
        t1 = benchmark.TEST_BEGIN
        lead = pd.Timedelta(hours=6)
        rows = pd.DataFrame([
            {"station": "CA02_Timau2", "origin": t0 - 2 * lead, "valid_at": t0 - lead},
            {"station": "CA02_Timau2", "origin": t0 - lead, "valid_at": t0},
            {"station": "CA02_Timau2", "origin": t0, "valid_at": t0 + lead},
            {"station": "CA04_Likii", "origin": t0 - 2 * lead, "valid_at": t0 - lead},
            {"station": "CA04_Likii", "origin": t1, "valid_at": t1 + lead},
            {"station": "CA02_Timau2", "origin": t1, "valid_at": t1 + lead},
        ])
        parts = benchmark.partitions(rows)
        expected = {"train": [0], "validation": [2], "later_seen_gauges": [5], "later_held_out_gauges": [4]}
        self.assertEqual({k: v.index.tolist() for k, v in parts.items()}, expected)
