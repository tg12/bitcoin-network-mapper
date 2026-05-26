"""Bandwidth-to-price-direction predictor.

Thesis: Extreme Bitcoin P2P network bandwidth anomalies identify rare short-horizon
regimes in which the conditional distribution of BTC returns differs from normal
periods.  This is a crisis-detector first, a price predictor second.

Design decisions:

  DEAD ZONE (fold-local):  Only label samples with |forward log-return| above a
              per-fold threshold.  Threshold = DEAD_ZONE_PCTILE-th percentile of
              realized |returns| computed from the training window only.
              Applying the threshold globally leaks future volatility-regime
              information into target construction; fold-local estimation is causal.
              The final model uses a global percentile (correct: it is now-only).

  ANOMALY GATE: Model only speaks when abs(bw_zscore) >= ANOMALY_GATE.
              Gate applied in live inference AND in walk-forward evaluation.

  PERSISTENCE GATE: Model only speaks when anomaly has persisted for at least
              PERSIST_MIN consecutive bars.  Single-bar spikes are artifact-prone.
              Walk-forward approximates this via bw_zscore_lag1 >= ANOMALY_GATE.
              Live inference uses a full consecutive-bar count.

  LIVE PROBA: When gated (low z-score or insufficient persistence), proba_up = 0.5.

  FEATURES (3): bw_zscore, bw_zscore_lag1, reachable_zscore.
              Excluded: MA ratios (correlated with bw_zscore), raw levels
              (nonstationary), acceleration (noisy at this sample size).

  WALK-FORWARD EVALUATION mirrors the actual live rule exactly:
              1. Fold-local dead zone filters both training and validation labels.
              2. Gate: abs(bw_zscore) >= ANOMALY_GATE
              3. Persistence proxy: bw_zscore_lag1 >= ANOMALY_GATE (2-bar proxy)
              4. If gate+persist + p > PROB_BULL: BULLISH signal
              5. If gate+persist + p < PROB_BEAR: BEARISH signal
              6. Otherwise: no signal
              Reports precision, mean/median P&L, worst loss, per-direction returns,
              coverage (fired_n / total unfiltered validation observations).

  MOMENTUM BASELINE: horizon-matched, computed on the same filtered sample
              universe as the final model, not on the raw price series.

  EVENT STUDY: Positive tail split finely (+1 to +2, +2 to +3, Z > +3).
              Persistence dimension: each (bucket, horizon) cell reported for
              minimum-persistence levels 1, 2, and 3 consecutive anomaly bars.
              Enables direct comparison of single-bar spikes vs sustained anomalies.

  RETAINED SAMPLE LOG: Sample counts logged after each filter stage.
"""

from __future__ import annotations

import logging
import math
from dataclasses import dataclass, field

logger = logging.getLogger("bitcoin_network_mapper.predictor")

# ── Constants ────────────────────────────────────────────────────────────────
LOOKAHEAD = 6  # snapshots ahead (~1 hour at default 10-min interval).
MIN_SAMPLES = 50  # minimum priced snapshots before training.
ZSCORE_WINDOW = 20  # baseline window for z-score anomaly detection.
DEAD_ZONE_PCTILE = 25  # drop bottom N-th percentile of |returns| as noise.
ANOMALY_GATE = 1.5  # |bw_zscore| must exceed this for model to speak.
PERSIST_MIN = 2  # minimum consecutive anomaly bars for live signal.
PROB_BULL = 0.62  # probability threshold for bullish signal.
PROB_BEAR = 0.38  # probability threshold for bearish signal.
WF_MIN_TRAIN = 20  # minimum training rows per walk-forward fold.
WF_STEP = 5  # validation window per fold.

FEATURE_NAMES = ["bw_zscore", "bw_zscore_lag1", "reachable_zscore"]
FEATURE_START = ZSCORE_WINDOW + 2  # first index with a full baseline window.
PERSIST_LEVELS = [1, 2, 3]  # event-study persistence dimensions.

# Positive tail split finely: +2 to +3 and >+3 are distinct anomaly magnitudes.
EVENT_BUCKETS = [
    ("Z < -1", lambda z: z < -1.0),
    ("-1 to +1", lambda z: -1.0 <= z < 1.0),
    ("+1 to +2", lambda z: 1.0 <= z < 2.0),
    ("+2 to +3", lambda z: 2.0 <= z < 3.0),
    ("Z > +3", lambda z: z >= 3.0),
]
EVENT_HORIZONS = [1, 6, 12]


# ── Data classes ─────────────────────────────────────────────────────────────


@dataclass
class PredictionResult:
    trained: bool
    proba_up: float = 0.5  # 0.5 when gated.
    signal: str = "INSUFFICIENT DATA"
    signal_short: str = "WAIT"
    gated: bool = False
    persistence: int = 0  # consecutive anomaly bars at latest snapshot.
    # Walk-forward metrics (fold-local dead zone, gate+persist-aligned).
    wf_accuracy_mean: float = 0.0
    wf_accuracy_std: float = 0.0
    wf_brier_mean: float = 0.5
    wf_fired_n: int = 0  # total signals fired across all WF folds.
    wf_fired_prec: float = 0.0  # precision on fired signals.
    wf_fired_ret_pct: float = 0.0  # mean signed P&L on fired signals (%).
    wf_fired_med_pct: float = 0.0  # median signed P&L on fired signals (%).
    wf_fired_worst: float = 0.0  # worst single outcome (%).
    wf_bull_ret_pct: float = 0.0  # mean return on bullish calls (%).
    wf_bear_ret_pct: float = 0.0  # mean return on bearish calls (%).
    wf_coverage: float = 0.0  # fired_n / total_val_points.
    # Baselines (same filtered sample as model).
    baseline_accuracy: float = 0.0  # majority class.
    momentum_accuracy: float = 0.0  # horizon-matched.
    n_samples: int = 0
    n_train: int = 0  # usable rows after global dead-zone filter.
    zscore: float = 0.0
    lookahead: int = LOOKAHEAD
    dead_zone_pct: float = 0.0  # global dead-zone threshold (%, for display).
    feature_weights: dict[str, float] = field(default_factory=dict)
    rolling: list[dict[str, object]] = field(default_factory=list)
    event_study: list[dict[str, object]] = field(default_factory=list)
    message: str = ""


# ── Maths helpers ────────────────────────────────────────────────────────────


def _mean(v: list[float]) -> float:
    return sum(v) / len(v) if v else 0.0


def _std(v: list[float]) -> float:
    if len(v) < 2:
        return 0.0
    m = _mean(v)
    return math.sqrt(sum((x - m) ** 2 for x in v) / (len(v) - 1))


def _median(v: list[float]) -> float:
    if not v:
        return 0.0
    s = sorted(v)
    mid = len(s) // 2
    return s[mid] if len(s) % 2 else (s[mid - 1] + s[mid]) / 2.0


def _percentile_abs(vals: list[float], pctile: int) -> float:
    """N-th percentile of absolute values; used for fold-local dead-zone."""
    if not vals:
        return 0.0
    s = sorted(abs(v) for v in vals)
    return s[min(int(len(s) * pctile / 100), len(s) - 1)]


def _zscore(value: float, window: list[float]) -> float:
    if len(window) < 3:
        return 0.0
    m = _mean(window)
    s = _std(window)
    return (value - m) / s if s > 0 else 0.0


def _sigmoid(x: float) -> float:
    return 1.0 / (1.0 + math.exp(-max(-500.0, min(500.0, x))))


# ── Feature engineering ──────────────────────────────────────────────────────


def _bw_z(bandwidths: list[float], idx: int) -> float:
    return _zscore(bandwidths[idx], bandwidths[max(0, idx - ZSCORE_WINDOW) : idx])


def _build_features(bandwidths: list[float], reachable: list[int], idx: int) -> list[float]:
    """3-feature vector.  Requires idx >= FEATURE_START."""
    bwz = _bw_z(bandwidths, idx)
    bwz1 = _bw_z(bandwidths, idx - 1)
    rw = [float(r) for r in reachable[max(0, idx - ZSCORE_WINDOW) : idx]]
    reachz = _zscore(float(reachable[idx]), rw)
    return [bwz, bwz1, reachz]


# ── Persistence ───────────────────────────────────────────────────────────────


def _consecutive_anomaly_bars(bandwidths: list[float], idx: int, threshold: float) -> int:
    """Count consecutive bars ending at idx (inclusive) with |bw_zscore| >= threshold."""
    count = 0
    for i in range(idx, max(FEATURE_START - 1, idx - 10), -1):
        if abs(_bw_z(bandwidths, i)) >= threshold:
            count += 1
        else:
            break
    return count


# ── Logistic regression ──────────────────────────────────────────────────────


class _LR:
    """L2-regularized logistic regression via gradient descent with early stopping."""

    def __init__(
        self, lr: float = 0.05, epochs: int = 800, l2: float = 0.02, patience: int = 25
    ) -> None:
        self.lr = lr
        self.epochs = epochs
        self.l2 = l2
        self.patience = patience
        self.weights: list[float] = []
        self.bias: float = 0.0
        self.fm: list[float] = []
        self.fs: list[float] = []

    def _scale(self, X: list[list[float]]) -> list[list[float]]:
        nf = len(X[0])
        self.fm = [_mean([r[j] for r in X]) for j in range(nf)]
        self.fs = [max(_std([r[j] for r in X]), 1e-8) for j in range(nf)]
        return [[(r[j] - self.fm[j]) / self.fs[j] for j in range(nf)] for r in X]

    def _loss(self, Xs: list[list[float]], y: list[int]) -> float:
        total = sum(
            -(
                yi
                * math.log(
                    max(
                        1e-15,
                        p := _sigmoid(sum(w * x for w, x in zip(self.weights, xi)) + self.bias),
                    )
                )
                + (1 - yi) * math.log(max(1e-15, 1 - p))
            )
            for xi, yi in zip(Xs, y)
        )
        return total / len(y) + self.l2 * sum(w * w for w in self.weights) / 2

    def fit(self, X: list[list[float]], y: list[int]) -> None:
        Xs = self._scale(X)
        nf = len(Xs[0])
        n = len(Xs)
        self.weights = [0.0] * nf
        self.bias = 0.0
        bw = list(self.weights)
        bb = 0.0
        bl = float("inf")
        ni = 0
        for ep in range(self.epochs):
            gw = [0.0] * nf
            gb = 0.0
            for xi, yi in zip(Xs, y):
                e = _sigmoid(sum(w * x for w, x in zip(self.weights, xi)) + self.bias) - yi
                for j in range(nf):
                    gw[j] += e * xi[j]
                gb += e
            self.weights = [w - self.lr * (g / n + self.l2 * w) for w, g in zip(self.weights, gw)]
            self.bias -= self.lr * (gb / n)
            if ep % 10 == 0:
                lo = self._loss(Xs, y)
                if lo < bl - 1e-6:
                    bl = lo
                    bw = list(self.weights)
                    bb = self.bias
                    ni = 0
                else:
                    ni += 1
                    if ni >= self.patience:
                        break
        self.weights = bw
        self.bias = bb

    def predict_proba(self, x: list[float]) -> float:
        xs = [(x[j] - self.fm[j]) / self.fs[j] for j in range(len(x))]
        return _sigmoid(sum(w * xi for w, xi in zip(self.weights, xs)) + self.bias)

    def score(self, X: list[list[float]], y: list[int]) -> float:
        return (
            _mean(
                [
                    1.0 if (1 if self.predict_proba(xi) >= 0.5 else 0) == yi else 0.0
                    for xi, yi in zip(X, y)
                ]
            )
            if y
            else 0.0
        )

    def brier(self, X: list[list[float]], y: list[int]) -> float:
        return _mean([(self.predict_proba(xi) - yi) ** 2 for xi, yi in zip(X, y)]) if y else 0.5


# ── Walk-forward CV (fold-local dead zone, gate+persist-aligned) ──────────────


def _walk_forward_cv(
    X_all: list[list[float]],
    returns_all: list[float],
) -> dict[str, float]:
    """
    Expanding walk-forward that is time-causal and mirrors the live decision rule.

    At each fold the dead-zone threshold is estimated from training returns only,
    then applied to filter both training and validation labels.  This eliminates
    leakage of future volatility-regime information into target construction.

    Gate check:      abs(xi[0]) >= ANOMALY_GATE  (bw_zscore, unscaled)
    Persistence:     abs(xi[1]) >= ANOMALY_GATE  (bw_zscore_lag1 proxy for 2-bar)
    Direction:       p > PROB_BULL  =>  BULLISH
                     p < PROB_BEAR  =>  BEARISH

    Coverage denominator = total unfiltered validation observations (the set
    over which the live model would be evaluated).
    """
    accs: list[float] = []
    brs: list[float] = []
    bull_correct = bull_total = 0
    bear_correct = bear_total = 0
    bull_rets: list[float] = []
    bear_rets: list[float] = []
    total_val = 0

    t = WF_MIN_TRAIN
    while t + WF_STEP <= len(X_all):
        rtr = returns_all[:t]
        xva_raw = X_all[t : t + WF_STEP]
        rva_raw = returns_all[t : t + WF_STEP]

        # fold-local dead zone from training returns only (closes leakage).
        dz = _percentile_abs(rtr, DEAD_ZONE_PCTILE)

        # filter training set.
        Xtr = [X_all[i] for i in range(t) if abs(rtr[i]) >= dz]
        ytr = [1 if rtr[i] > 0 else 0 for i in range(t) if abs(rtr[i]) >= dz]

        if len(set(ytr)) < 2 or len(ytr) < 4:
            t += WF_STEP
            continue

        # filter validation with the same threshold.
        val_pairs = [(xva_raw[i], rva_raw[i]) for i in range(len(rva_raw)) if abs(rva_raw[i]) >= dz]
        total_val += len(rva_raw)  # unfiltered count: denominator for coverage.

        m = _LR()
        m.fit(Xtr, ytr)

        if val_pairs:
            Xva = [p[0] for p in val_pairs]
            yva = [1 if p[1] > 0 else 0 for p in val_pairs]
            rva = [p[1] for p in val_pairs]
            accs.append(m.score(Xva, yva))
            brs.append(m.brier(Xva, yva))

            for xi, yi, ri in zip(Xva, yva, rva):
                raw_z = xi[0]  # bw_zscore (unscaled).
                raw_z1 = xi[1]  # bw_zscore_lag1 (unscaled).
                if abs(raw_z) < ANOMALY_GATE:
                    continue
                # persistence proxy using lag feature (mirrors PERSIST_MIN = 2).
                if PERSIST_MIN >= 2 and abs(raw_z1) < ANOMALY_GATE:
                    continue
                p = m.predict_proba(xi)
                if p > PROB_BULL:
                    bull_total += 1
                    bull_correct += yi == 1
                    bull_rets.append(ri)  # positive = price rose = correct bull.
                elif p < PROB_BEAR:
                    bear_total += 1
                    bear_correct += yi == 0
                    bear_rets.append(-ri)  # negated: positive = correct bear.

        t += WF_STEP

    fired_n = bull_total + bear_total
    fired_prec = (bull_correct + bear_correct) / fired_n if fired_n else 0.0
    all_rets = bull_rets + bear_rets
    fired_ret = _mean(all_rets) * 100 if all_rets else 0.0
    fired_med = _median(all_rets) * 100 if all_rets else 0.0
    fired_worst = min(all_rets) * 100 if all_rets else 0.0
    bull_ret = _mean(bull_rets) * 100 if bull_rets else 0.0
    bear_ret = _mean(bear_rets) * 100 if bear_rets else 0.0
    coverage = fired_n / total_val if total_val else 0.0

    return {
        "acc_mean": _mean(accs) if accs else 0.0,
        "acc_std": _std(accs) if accs else 0.0,
        "brier": _mean(brs) if brs else 0.5,
        "fired_n": fired_n,
        "fired_prec": fired_prec,
        "fired_ret": fired_ret,
        "fired_med": fired_med,
        "fired_worst": fired_worst,
        "bull_ret": bull_ret,
        "bear_ret": bear_ret,
        "coverage": coverage,
    }


# ── Baselines ─────────────────────────────────────────────────────────────────


def _majority_acc(y: list[int]) -> float:
    return max(sum(y), len(y) - sum(y)) / len(y) if y else 0.5


def _momentum_acc_on_sample(prices: list[float], valid_idx: list[int], lookahead: int) -> float:
    """Horizon-matched momentum on the same filtered sample used by the final model.
    Uses the same rows, same label definition, same evaluation universe."""
    correct = total = 0
    for i in valid_idx:
        if i < FEATURE_START + lookahead or i + lookahead >= len(prices):
            continue
        if prices[i - lookahead] <= 0 or prices[i] <= 0 or prices[i + lookahead] <= 0:
            continue
        past_dir = 1 if prices[i] > prices[i - lookahead] else 0
        actual = 1 if prices[i + lookahead] > prices[i] else 0
        if past_dir == actual:
            correct += 1
        total += 1
    return correct / total if total else 0.5


# ── Event study ───────────────────────────────────────────────────────────────


def _event_study(bandwidths: list[float], prices: list[float]) -> list[dict[str, object]]:
    """Forward BTC return statistics by (z-score bucket, horizon, min-persistence).

    persist = minimum consecutive bars with |bw_zscore| >= ANOMALY_GATE at index i.
    For normal-regime buckets (-1 to +1), persist >= 2 rows will be naturally sparse.
    For anomalous buckets, increasing persist isolates sustained anomalies from spikes
    and tests whether persistence strengthens the predictive relationship.
    """
    n = len(bandwidths)
    rows: list[dict[str, object]] = []

    for label, bucket_fn in EVENT_BUCKETS:
        for h in EVENT_HORIZONS:
            for min_p in PERSIST_LEVELS:
                rets: list[float] = []
                for i in range(FEATURE_START, n - h):
                    z = _bw_z(bandwidths, i)
                    if not bucket_fn(z):
                        continue
                    if prices[i] <= 0 or prices[i + h] <= 0:
                        continue
                    if _consecutive_anomaly_bars(bandwidths, i, ANOMALY_GATE) < min_p:
                        continue
                    rets.append(math.log(prices[i + h] / prices[i]))
                if rets:
                    rows.append(
                        {
                            "bucket": label,
                            "horizon": h,
                            "persist": min_p,
                            "count": len(rets),
                            "hit_rate": round(sum(1 for r in rets if r > 0) / len(rets), 3),
                            "mean_return_pct": round(_mean(rets) * 100, 4),
                            "median_return_pct": round(_median(rets) * 100, 4),
                            "vol_pct": round(_std(rets) * 100, 4),
                        }
                    )
                else:
                    rows.append(
                        {
                            "bucket": label,
                            "horizon": h,
                            "persist": min_p,
                            "count": 0,
                            "hit_rate": None,
                            "mean_return_pct": None,
                            "median_return_pct": None,
                            "vol_pct": None,
                        }
                    )
    return rows


# ── Main entry point ──────────────────────────────────────────────────────────


def run_prediction(history: list[dict[str, object]]) -> PredictionResult:
    """Train on stored history; return current signal + rolling probabilities."""
    priced = [
        r for r in history if r.get("price_usd") is not None and (r.get("total_bandwidth") or 0) > 0
    ]
    n = len(priced)

    if n < MIN_SAMPLES + LOOKAHEAD:
        needed = MIN_SAMPLES + LOOKAHEAD
        return PredictionResult(
            trained=False,
            n_samples=n,
            lookahead=LOOKAHEAD,
            message=f"Need {needed} priced cycles, have {n}. ~{max(0, needed - n)} more.",
        )

    bandwidths = [float(r["total_bandwidth"]) for r in priced]
    prices = [float(r["price_usd"]) for r in priced]
    reachable = [int(r.get("reachable_count") or 0) for r in priced]
    snap_ids = [r["id"] for r in priced]
    timestamps = [r.get("created_at") for r in priced]

    # Level-0 evidence: event study with persistence dimension.
    event_study = _event_study(bandwidths, prices)

    # ── Build all features without dead-zone filter ────────────────────────
    # Walk-forward applies fold-local dead zone internally.
    raw_n = n - FEATURE_START - LOOKAHEAD
    logger.info(
        "Sample pipeline: total_priced=%d  feature_start=%d  raw_window=%d", n, FEATURE_START, raw_n
    )

    X_all: list[list[float]] = []
    returns_all: list[float] = []
    valid_idx_all: list[int] = []

    for i in range(FEATURE_START, n - LOOKAHEAD):
        if prices[i] <= 0 or prices[i + LOOKAHEAD] <= 0:
            continue
        log_ret = math.log(prices[i + LOOKAHEAD] / prices[i])
        X_all.append(_build_features(bandwidths, reachable, i))
        returns_all.append(log_ret)
        valid_idx_all.append(i)

    if len(X_all) < WF_MIN_TRAIN + WF_STEP:
        return PredictionResult(
            trained=False,
            n_samples=n,
            lookahead=LOOKAHEAD,
            event_study=event_study,
            message=f"Need {WF_MIN_TRAIN + WF_STEP} priced feature rows, have {len(X_all)}.",
        )

    # ── Walk-forward with fold-local dead zone ──────────────────────────────
    wf = _walk_forward_cv(X_all, returns_all)
    logger.info(
        "WF: acc=%.2f+-%.2f brier=%.3f fired=%d prec=%.2f "
        "mean=%.4f%% med=%.4f%% worst=%.4f%% cov=%.2f",
        wf["acc_mean"],
        wf["acc_std"],
        wf["brier"],
        wf["fired_n"],
        wf["fired_prec"],
        wf["fired_ret"],
        wf["fired_med"],
        wf["fired_worst"],
        wf["coverage"],
    )

    # ── Global dead zone for final model and display ───────────────────────
    # Global estimate is correct for the final model (trained on all data to now).
    dead_zone = _percentile_abs(returns_all, DEAD_ZONE_PCTILE)
    logger.info("Global dead-zone threshold: %.5f (%.4f%%)", dead_zone, dead_zone * 100)

    X_filt = [x for x, r in zip(X_all, returns_all) if abs(r) >= dead_zone]
    y_filt = [1 if r > 0 else 0 for r in returns_all if abs(r) >= dead_zone]
    valid_idx_filt = [i for i, r in zip(valid_idx_all, returns_all) if abs(r) >= dead_zone]

    pct_retained = 100 * len(X_filt) / max(1, raw_n)
    class_balance = sum(y_filt) / len(y_filt) if y_filt else 0.5
    logger.info(
        "Final model sample: retained=%d/%d (%.0f%%)  class_balance=%.2f",
        len(X_filt),
        raw_n,
        pct_retained,
        class_balance,
    )

    if not X_filt:
        return PredictionResult(
            trained=False,
            n_samples=n,
            lookahead=LOOKAHEAD,
            dead_zone_pct=round(dead_zone * 100, 4),
            event_study=event_study,
            message="Dead-zone filter removed all samples for final model.",
        )

    # ── Baselines on the same filtered sample as the final model ──────────
    majority = _majority_acc(y_filt)
    momentum = _momentum_acc_on_sample(prices, valid_idx_filt, LOOKAHEAD)
    logger.info("Baselines: majority=%.2f  momentum=%.2f", majority, momentum)

    if wf["acc_mean"] - majority < 0.02:
        logger.warning(
            "WF acc %.2f barely exceeds majority %.2f — signal may be noise.",
            wf["acc_mean"],
            majority,
        )

    # ── Final model on all globally-retained data ──────────────────────────
    final = _LR()
    final.fit(X_filt, y_filt)
    feature_weights = {name: round(w, 4) for name, w in zip(FEATURE_NAMES, final.weights)}
    logger.info(
        "Feature weights: %s  bias=%.4f",
        {k: f"{v:+.3f}" for k, v in feature_weights.items()},
        final.bias,
    )

    # ── Rolling probabilities (in-sample diagnostic) ───────────────────────
    rolling: list[dict[str, object]] = []
    for k, i in enumerate(valid_idx_filt):
        p = final.predict_proba(X_filt[k])
        bwz = _bw_z(bandwidths, i)
        rolling.append(
            {
                "snapshot_id": snap_ids[i],
                "created_at": timestamps[i],
                "proba_up": round(p, 4),
                "price_usd": prices[i],
                "total_bandwidth": bandwidths[i],
                "zscore": round(bwz, 3),
            }
        )

    # ── Current signal: anomaly gate + persistence gate ────────────────────
    latest_features = _build_features(bandwidths, reachable, n - 1)
    latest_z = _bw_z(bandwidths, n - 1)
    persistence = _consecutive_anomaly_bars(bandwidths, n - 1, ANOMALY_GATE)

    z_gated = abs(latest_z) < ANOMALY_GATE
    p_gated = persistence < PERSIST_MIN
    gated = z_gated or p_gated

    if gated:
        proba_up = 0.5
        if z_gated:
            signal = f"NEUTRAL — z-score {latest_z:+.2f} below anomaly gate +-{ANOMALY_GATE}"
        else:
            signal = (
                f"NEUTRAL — anomaly present (Z={latest_z:+.2f}) "
                f"but only {persistence}/{PERSIST_MIN} consecutive bars"
            )
        signal_short = "NEUTRAL"
    else:
        proba_up = final.predict_proba(latest_features)
        if proba_up > PROB_BULL:
            signal, signal_short = "BULLISH — bandwidth anomaly suggests upward pressure", "BULLISH"
        elif proba_up < PROB_BEAR:
            signal, signal_short = (
                "BEARISH — anomaly pattern consistent with contraction",
                "BEARISH",
            )
        else:
            signal, signal_short = "NEUTRAL — anomaly present but direction ambiguous", "NEUTRAL"
        signal += f"  |  Z={latest_z:+.1f}  persist={persistence} bars"

    return PredictionResult(
        trained=True,
        proba_up=round(proba_up, 4),
        signal=signal,
        signal_short=signal_short,
        gated=gated,
        persistence=persistence,
        wf_accuracy_mean=round(wf["acc_mean"], 3),
        wf_accuracy_std=round(wf["acc_std"], 3),
        wf_brier_mean=round(wf["brier"], 3),
        wf_fired_n=wf["fired_n"],
        wf_fired_prec=round(wf["fired_prec"], 3),
        wf_fired_ret_pct=round(wf["fired_ret"], 4),
        wf_fired_med_pct=round(wf["fired_med"], 4),
        wf_fired_worst=round(wf["fired_worst"], 4),
        wf_bull_ret_pct=round(wf["bull_ret"], 4),
        wf_bear_ret_pct=round(wf["bear_ret"], 4),
        wf_coverage=round(wf["coverage"], 3),
        baseline_accuracy=round(majority, 3),
        momentum_accuracy=round(momentum, 3),
        n_samples=n,
        n_train=len(X_filt),
        zscore=round(latest_z, 3),
        lookahead=LOOKAHEAD,
        dead_zone_pct=round(dead_zone * 100, 4),
        feature_weights=feature_weights,
        rolling=rolling,
        event_study=event_study,
    )
