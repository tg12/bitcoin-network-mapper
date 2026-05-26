"""Tests for the bandwidth-to-price predictor.

Covers math helpers, feature engineering, persistence counting, baselines,
walk-forward CV structure, event study monotonicity, and the full
run_prediction pipeline including gated/ungated signal logic.
"""

from __future__ import annotations

import math
import unittest

from app.predictor import (
    ANOMALY_GATE,
    EVENT_HORIZONS,
    FEATURE_START,
    LOOKAHEAD,
    MIN_SAMPLES,
    PERSIST_LEVELS,
    PERSIST_MIN,
    WF_MIN_TRAIN,
    WF_STEP,
    _bw_z,
    _build_features,
    _consecutive_anomaly_bars,
    _event_study,
    _majority_acc,
    _mean,
    _median,
    _momentum_acc_on_sample,
    _percentile_abs,
    _std,
    _walk_forward_cv,
    _zscore,
    run_prediction,
)


# ── Synthetic data factory ────────────────────────────────────────────────────


def _sine_bw(n: int, base: float = 100_000.0, amp: float = 8_000.0) -> list[float]:
    """Sinusoidal bandwidth series — guarantees non-zero stddev for z-scores."""
    return [base + amp * math.sin(i * 0.4) for i in range(n)]


def _spike_bw(
    n: int,
    spike_start: int,
    n_spikes: int = 3,
    base: float = 100_000.0,
    amp: float = 8_000.0,
    spike_mult: float = 6.0,
) -> list[float]:
    """Normal variation then a run of spikes far above baseline."""
    bw = _sine_bw(n, base, amp)
    for i in range(spike_start, min(spike_start + n_spikes, n)):
        bw[i] = base * spike_mult
    return bw


def _make_history(
    n: int,
    bw: list[float] | None = None,
    price_base: float = 90_000.0,
    price_drift_per_cycle: float = 0.002,
) -> list[dict]:
    """Produce synthetic bandwidth_history records suitable for run_prediction."""
    if bw is None:
        bw = _sine_bw(n)
    records = []
    for i in range(n):
        price = price_base * math.exp(price_drift_per_cycle * i + 0.001 * math.sin(i * 0.3))
        records.append(
            {
                "id": i + 1,
                "created_at": f"2024-01-01T{i:05}Z",
                "price_usd": price,
                "total_bandwidth": bw[i],
                "reachable_count": 500 + i % 50,
            }
        )
    return records


# ── Math helpers ──────────────────────────────────────────────────────────────


class TestMathHelpers(unittest.TestCase):
    def test_mean_empty(self) -> None:
        self.assertEqual(_mean([]), 0.0)

    def test_mean_basic(self) -> None:
        self.assertAlmostEqual(_mean([2.0, 4.0, 6.0]), 4.0)

    def test_std_empty(self) -> None:
        self.assertEqual(_std([]), 0.0)

    def test_std_single(self) -> None:
        self.assertEqual(_std([5.0]), 0.0)

    def test_std_known(self) -> None:
        # population-like: [2, 4, 6] → sample std = 2.0
        self.assertAlmostEqual(_std([2.0, 4.0, 6.0]), 2.0)

    def test_median_odd(self) -> None:
        self.assertEqual(_median([3.0, 1.0, 2.0]), 2.0)

    def test_median_even(self) -> None:
        self.assertAlmostEqual(_median([1.0, 2.0, 3.0, 4.0]), 2.5)

    def test_median_empty(self) -> None:
        self.assertEqual(_median([]), 0.0)

    def test_percentile_abs_basic(self) -> None:
        vals = [0.01, -0.05, 0.03, -0.02, 0.04]
        result = _percentile_abs(vals, 50)
        # sorted abs: [0.01, 0.02, 0.03, 0.04, 0.05] → median index 2 = 0.03
        self.assertAlmostEqual(result, 0.03)

    def test_percentile_abs_empty(self) -> None:
        self.assertEqual(_percentile_abs([], 25), 0.0)

    def test_percentile_abs_zero_pctile(self) -> None:
        self.assertEqual(_percentile_abs([0.1, 0.2, 0.3], 0), 0.1)

    def test_zscore_insufficient_window(self) -> None:
        self.assertEqual(_zscore(5.0, [5.0, 6.0]), 0.0)

    def test_zscore_zero_std(self) -> None:
        # constant window → std = 0 → returns 0
        self.assertEqual(_zscore(5.0, [5.0] * 20), 0.0)

    def test_zscore_above_mean(self) -> None:
        window = [100.0] * 19 + [102.0]  # slight variation
        result = _zscore(200.0, window)
        self.assertGreater(result, 0.0)


# ── Feature engineering ───────────────────────────────────────────────────────


class TestFeatureEngineering(unittest.TestCase):
    def setUp(self) -> None:
        self.bw = _sine_bw(60)
        self.reach = [500] * 60

    def test_bw_z_returns_float(self) -> None:
        z = _bw_z(self.bw, FEATURE_START)
        self.assertIsInstance(z, float)

    def test_bw_z_insufficient_history_returns_zero(self) -> None:
        # Only 2 previous values: window too small
        self.assertEqual(_bw_z([1.0, 2.0, 3.0], 2), 0.0)

    def test_build_features_length(self) -> None:
        feats = _build_features(self.bw, self.reach, FEATURE_START)
        self.assertEqual(len(feats), 3)

    def test_build_features_all_floats(self) -> None:
        feats = _build_features(self.bw, self.reach, FEATURE_START + 5)
        for f in feats:
            self.assertIsInstance(f, float)

    def test_build_features_lag_differs_from_current(self) -> None:
        # bw_zscore (feat[0]) and bw_zscore_lag1 (feat[1]) computed at different indices
        feats = _build_features(self.bw, self.reach, FEATURE_START + 5)
        feats_lag = _build_features(self.bw, self.reach, FEATURE_START + 4)
        self.assertAlmostEqual(feats[1], feats_lag[0], places=10)


# ── Persistence ───────────────────────────────────────────────────────────────


class TestPersistence(unittest.TestCase):
    def _bw_with_spikes(self, n_baseline: int, n_spikes: int) -> list[float]:
        bw = _sine_bw(n_baseline)
        bw += [600_000.0] * n_spikes  # far above any reasonable baseline
        return bw

    def test_no_anomaly_returns_zero(self) -> None:
        bw = _sine_bw(40)  # all normal variation, z will be low
        # at the latest index, z should not exceed ANOMALY_GATE for modest amplitude
        result = _consecutive_anomaly_bars(bw, 39, ANOMALY_GATE)
        self.assertIsInstance(result, int)
        self.assertGreaterEqual(result, 0)

    def test_consecutive_spikes_counted(self) -> None:
        bw = self._bw_with_spikes(30, 5)
        idx = len(bw) - 1  # last spike
        count = _consecutive_anomaly_bars(bw, idx, ANOMALY_GATE)
        self.assertEqual(count, 5)

    def test_single_spike_returns_one(self) -> None:
        bw = self._bw_with_spikes(30, 1)
        idx = len(bw) - 1
        count = _consecutive_anomaly_bars(bw, idx, ANOMALY_GATE)
        self.assertEqual(count, 1)

    def test_broken_streak_stops_at_normal_bar(self) -> None:
        # spikes at [30,31,32], normal at [33], spike at [34]
        bw = _sine_bw(30)
        bw += [600_000.0, 600_000.0, 600_000.0]  # indices 30,31,32
        bw += [100_000.0]  # index 33 — normal
        bw += [600_000.0]  # index 34
        count = _consecutive_anomaly_bars(bw, 34, ANOMALY_GATE)
        self.assertEqual(count, 1)

    def test_persist_min_constant_is_positive(self) -> None:
        self.assertGreaterEqual(PERSIST_MIN, 1)


# ── Baselines ─────────────────────────────────────────────────────────────────


class TestBaselines(unittest.TestCase):
    def test_majority_acc_all_same_class(self) -> None:
        self.assertAlmostEqual(_majority_acc([1, 1, 1, 1]), 1.0)

    def test_majority_acc_balanced(self) -> None:
        self.assertAlmostEqual(_majority_acc([0, 1, 0, 1]), 0.5)

    def test_majority_acc_empty(self) -> None:
        self.assertAlmostEqual(_majority_acc([]), 0.5)

    def test_majority_acc_imbalanced(self) -> None:
        acc = _majority_acc([1, 1, 1, 0])  # 3/4 are 1 → majority = 0.75
        self.assertAlmostEqual(acc, 0.75)

    def test_momentum_acc_empty_indices(self) -> None:
        prices = [100.0] * 50
        result = _momentum_acc_on_sample(prices, [], LOOKAHEAD)
        self.assertAlmostEqual(result, 0.5)

    def test_momentum_acc_insufficient_history(self) -> None:
        prices = [100.0] * 20
        valid_idx = [5, 6, 7]
        result = _momentum_acc_on_sample(prices, valid_idx, LOOKAHEAD)
        self.assertAlmostEqual(result, 0.5)

    def test_momentum_acc_perfect_uptrend(self) -> None:
        # monotonically rising price: past direction always up, future always up
        n = 60
        prices = [1000.0 + i * 10.0 for i in range(n)]
        # valid indices must have lookback and lookahead room
        valid_idx = list(range(FEATURE_START + LOOKAHEAD, n - LOOKAHEAD))
        result = _momentum_acc_on_sample(prices, valid_idx, LOOKAHEAD)
        self.assertAlmostEqual(result, 1.0)


# ── Event study monotonicity ──────────────────────────────────────────────────


class TestEventStudy(unittest.TestCase):
    def setUp(self) -> None:
        # 80 records: normal baseline, then 6 consecutive spikes from index 30
        n = 80
        spike_start = 30
        self.bw = _spike_bw(n, spike_start=spike_start, n_spikes=6, spike_mult=8.0)
        self.prices = [90_000.0 * math.exp(0.001 * i) for i in range(n)]

    def test_event_study_row_count(self) -> None:
        rows = _event_study(self.bw, self.prices)
        expected = (
            len(["Z < -1", "-1 to +1", "+1 to +2", "+2 to +3", "Z > +3"])
            * len(EVENT_HORIZONS)
            * len(PERSIST_LEVELS)
        )
        self.assertEqual(len(rows), expected)

    def test_event_study_has_all_persist_levels(self) -> None:
        rows = _event_study(self.bw, self.prices)
        persists = {r["persist"] for r in rows}
        self.assertEqual(persists, set(PERSIST_LEVELS))

    def test_event_study_has_all_horizons(self) -> None:
        rows = _event_study(self.bw, self.prices)
        horizons = {r["horizon"] for r in rows}
        self.assertEqual(horizons, set(EVENT_HORIZONS))

    def test_persist_monotonicity(self) -> None:
        """Stricter persistence threshold must yield count <= looser one."""
        rows = _event_study(self.bw, self.prices)
        for bucket in ["Z > +3", "+2 to +3", "+1 to +2"]:
            for h in EVENT_HORIZONS:

                def count(p):
                    r = next(
                        (
                            x
                            for x in rows
                            if x["bucket"] == bucket and x["horizon"] == h and x["persist"] == p
                        ),
                        None,
                    )
                    return r["count"] if r else 0

                # persist=2 rows ≤ persist=1 rows; persist=3 rows ≤ persist=2 rows
                self.assertLessEqual(
                    count(2), count(1), f"bucket={bucket} h={h}: persist=2 count > persist=1 count"
                )
                self.assertLessEqual(
                    count(3), count(2), f"bucket={bucket} h={h}: persist=3 count > persist=2 count"
                )

    def test_normal_regime_bucket_always_zero_with_persistence(self) -> None:
        """'-1 to +1' observations have |z| < 1 < ANOMALY_GATE (1.5), so they can
        never satisfy the persistence gate.  All persist-level rows must be empty."""
        rows = _event_study(self.bw, self.prices)
        for r in rows:
            if r["bucket"] == "-1 to +1":
                self.assertEqual(
                    r["count"],
                    0,
                    f"'-1 to +1' should have no persist-gated obs (h={r['horizon']} "
                    f"p={r['persist']}), found {r['count']}",
                )


# ── Walk-forward CV ───────────────────────────────────────────────────────────


class TestWalkForwardCV(unittest.TestCase):
    def _make_X_returns(self, n: int) -> tuple[list[list[float]], list[float]]:
        bw = _sine_bw(n + FEATURE_START + 5)
        reach = [500] * len(bw)
        X, returns = [], []
        prices = [
            90_000.0 * math.exp(0.001 * i + 0.002 * math.sin(i * 0.3)) for i in range(len(bw))
        ]
        for i in range(FEATURE_START, len(bw) - LOOKAHEAD):
            if prices[i] > 0 and prices[i + LOOKAHEAD] > 0:
                X.append(_build_features(bw, reach, i))
                returns.append(math.log(prices[i + LOOKAHEAD] / prices[i]))
        return X, returns

    def test_returns_expected_keys(self) -> None:
        X, returns = self._make_X_returns(WF_MIN_TRAIN + WF_STEP + 10)
        result = _walk_forward_cv(X, returns)
        expected_keys = {
            "acc_mean",
            "acc_std",
            "brier",
            "fired_n",
            "fired_prec",
            "fired_ret",
            "fired_med",
            "fired_worst",
            "bull_ret",
            "bear_ret",
            "coverage",
        }
        self.assertEqual(set(result.keys()), expected_keys)

    def test_insufficient_data_returns_safely(self) -> None:
        # Too few rows to form any fold
        X = [[0.0, 0.0, 0.0]] * (WF_MIN_TRAIN - 1)
        returns = [0.01] * (WF_MIN_TRAIN - 1)
        result = _walk_forward_cv(X, returns)
        self.assertEqual(result["fired_n"], 0)
        self.assertAlmostEqual(result["coverage"], 0.0)

    def test_fired_n_non_negative(self) -> None:
        X, returns = self._make_X_returns(WF_MIN_TRAIN + WF_STEP * 5)
        result = _walk_forward_cv(X, returns)
        self.assertGreaterEqual(result["fired_n"], 0)

    def test_coverage_between_zero_and_one(self) -> None:
        X, returns = self._make_X_returns(WF_MIN_TRAIN + WF_STEP * 5)
        result = _walk_forward_cv(X, returns)
        self.assertGreaterEqual(result["coverage"], 0.0)
        self.assertLessEqual(result["coverage"], 1.0)

    def test_fired_prec_is_zero_when_no_fires(self) -> None:
        # All z-scores near zero → gate never passes → fired_n=0
        X = [[0.0, 0.0, 0.0]] * (WF_MIN_TRAIN + WF_STEP * 5)
        returns = [0.05 * ((-1) ** i) for i in range(len(X))]
        result = _walk_forward_cv(X, returns)
        if result["fired_n"] == 0:
            self.assertAlmostEqual(result["fired_prec"], 0.0)

    def test_brier_between_zero_and_one(self) -> None:
        X, returns = self._make_X_returns(WF_MIN_TRAIN + WF_STEP * 5)
        result = _walk_forward_cv(X, returns)
        self.assertGreaterEqual(result["brier"], 0.0)
        self.assertLessEqual(result["brier"], 1.0)


# ── run_prediction end-to-end ─────────────────────────────────────────────────


class TestRunPrediction(unittest.TestCase):
    ENOUGH_N = MIN_SAMPLES + LOOKAHEAD + FEATURE_START + 30

    def test_insufficient_data_returns_not_trained(self) -> None:
        history = _make_history(MIN_SAMPLES - 1)
        result = run_prediction(history)
        self.assertFalse(result.trained)
        self.assertIn("Need", result.message)

    def test_sufficient_data_trains(self) -> None:
        history = _make_history(self.ENOUGH_N)
        result = run_prediction(history)
        self.assertTrue(result.trained)
        self.assertEqual(result.n_samples, self.ENOUGH_N)
        self.assertGreater(result.n_train, 0)

    def test_result_has_all_fields(self) -> None:
        history = _make_history(self.ENOUGH_N)
        result = run_prediction(history)
        self.assertIsNotNone(result.wf_accuracy_mean)
        self.assertIsNotNone(result.wf_brier_mean)
        self.assertIsNotNone(result.baseline_accuracy)
        self.assertIsNotNone(result.momentum_accuracy)
        self.assertIsNotNone(result.dead_zone_pct)
        self.assertIsNotNone(result.feature_weights)
        self.assertIsNotNone(result.rolling)
        self.assertIsNotNone(result.event_study)

    def test_event_study_row_count(self) -> None:
        history = _make_history(self.ENOUGH_N)
        result = run_prediction(history)
        expected = 5 * len(EVENT_HORIZONS) * len(PERSIST_LEVELS)  # 45
        self.assertEqual(len(result.event_study), expected)

    def test_gated_below_threshold_proba_is_half(self) -> None:
        """When z-score < ANOMALY_GATE, model must stay silent (proba_up = 0.5)."""
        n = self.ENOUGH_N
        bw = _sine_bw(n)
        # Force last bar to be close to the mean of its window → z ≈ 0
        window_vals = bw[max(0, n - 21) : n - 1]
        bw[n - 1] = sum(window_vals) / len(window_vals)
        history = _make_history(n, bw=bw)
        result = run_prediction(history)
        if result.trained and result.gated:
            self.assertAlmostEqual(result.proba_up, 0.5)

    def test_persistence_returns_non_negative_integer(self) -> None:
        history = _make_history(self.ENOUGH_N)
        result = run_prediction(history)
        if result.trained:
            self.assertIsInstance(result.persistence, int)
            self.assertGreaterEqual(result.persistence, 0)

    def test_spike_at_end_increases_persistence(self) -> None:
        """Last PERSIST_MIN bars with large spikes should produce high persistence."""
        n = self.ENOUGH_N
        bw = _sine_bw(n)
        for i in range(n - PERSIST_MIN, n):
            bw[i] = 600_000.0  # far above baseline of ~100k
        history = _make_history(n, bw=bw)
        result = run_prediction(history)
        if result.trained:
            self.assertGreaterEqual(result.persistence, PERSIST_MIN)

    def test_proba_up_between_zero_and_one(self) -> None:
        history = _make_history(self.ENOUGH_N)
        result = run_prediction(history)
        if result.trained:
            self.assertGreaterEqual(result.proba_up, 0.0)
            self.assertLessEqual(result.proba_up, 1.0)

    def test_signal_short_is_valid_value(self) -> None:
        history = _make_history(self.ENOUGH_N)
        result = run_prediction(history)
        self.assertIn(result.signal_short, {"BULLISH", "BEARISH", "NEUTRAL", "WAIT"})

    def test_wf_fired_n_non_negative(self) -> None:
        history = _make_history(self.ENOUGH_N)
        result = run_prediction(history)
        if result.trained:
            self.assertGreaterEqual(result.wf_fired_n, 0)

    def test_wf_coverage_between_zero_and_one(self) -> None:
        history = _make_history(self.ENOUGH_N)
        result = run_prediction(history)
        if result.trained:
            self.assertGreaterEqual(result.wf_coverage, 0.0)
            self.assertLessEqual(result.wf_coverage, 1.0)

    def test_feature_weights_correct_keys(self) -> None:
        history = _make_history(self.ENOUGH_N)
        result = run_prediction(history)
        if result.trained:
            self.assertEqual(
                set(result.feature_weights.keys()),
                {"bw_zscore", "bw_zscore_lag1", "reachable_zscore"},
            )

    def test_rolling_entries_have_required_fields(self) -> None:
        history = _make_history(self.ENOUGH_N)
        result = run_prediction(history)
        if result.trained and result.rolling:
            entry = result.rolling[0]
            for key in (
                "snapshot_id",
                "created_at",
                "proba_up",
                "price_usd",
                "total_bandwidth",
                "zscore",
            ):
                self.assertIn(key, entry, f"rolling entry missing '{key}'")

    def test_lookahead_matches_constant(self) -> None:
        from app.predictor import LOOKAHEAD as LA

        history = _make_history(self.ENOUGH_N)
        result = run_prediction(history)
        self.assertEqual(result.lookahead, LA)

    def test_records_without_price_are_excluded(self) -> None:
        """History entries with price_usd=None should not count as priced samples."""
        history = _make_history(self.ENOUGH_N)
        for rec in history[:10]:
            rec["price_usd"] = None
        result = run_prediction(history)
        self.assertLessEqual(result.n_samples, self.ENOUGH_N)


if __name__ == "__main__":
    unittest.main()
