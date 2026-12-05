"""Consumption risk: per-customer Isolation Forest + percentile rules
(design section 4A).

Each customer is compared with its *own* history (offices are quiet at night,
hospitals run continuously). A high score is a risk signal, not proof of a leak.
"""

from __future__ import annotations

import itertools
from dataclasses import dataclass, field

import numpy as np
import pandas as pd
from sklearn.ensemble import IsolationForest

from . import config

FEATURES = ["usage_kl", "prev_usage_kl", "mean_24h_kl", "hour", "is_weekend",
            "dev_same_hour_kl", "mean_dev_6h_kl"]


@dataclass
class CustomerProfile:
    hour_median: dict            # (hour, is_weekend) -> median usage
    hour_scale: dict             # (hour, is_weekend) -> robust spread
    sustained_scale: float       # spread of 6h-mean deviation
    train_scores: np.ndarray = field(repr=False, default=None)  # sorted IF scores


def _base_frame(df: pd.DataFrame) -> pd.DataFrame:
    out = df[["customer_id", "timestamp_ist", "usage_kl"]].copy()
    out = out.sort_values(["customer_id", "timestamp_ist"]).reset_index(drop=True)
    out["hour"] = out["timestamp_ist"].dt.hour
    out["is_weekend"] = (out["timestamp_ist"].dt.dayofweek >= 5).astype(int)
    g = out.groupby("customer_id", sort=False)["usage_kl"]
    out["prev_usage_kl"] = g.shift(1)
    out["mean_24h_kl"] = g.transform(lambda s: s.shift(1).rolling(24, min_periods=6).mean())
    return out


def fit_profiles(train: pd.DataFrame) -> dict[str, CustomerProfile]:
    base = _base_frame(train)
    profiles = {}
    for cid, g in base.groupby("customer_id"):
        grp = g.dropna(subset=["usage_kl"]).groupby(["hour", "is_weekend"])["usage_kl"]
        med = grp.median()
        iqr = grp.quantile(0.75) - grp.quantile(0.25)
        floor = max(float(g["usage_kl"].median()) * 0.05, 0.01)
        scale = (iqr / 1.349).clip(lower=floor)
        profiles[cid] = CustomerProfile(med.to_dict(), scale.to_dict(), 1.0)
    # sustained scale needs deviations, computed with the medians above
    feats = build_features(train, profiles)
    for cid, g in feats.groupby("customer_id"):
        s = float(g["mean_dev_6h_kl"].std())
        profiles[cid].sustained_scale = s if np.isfinite(s) and s > 0 else 0.01
    return profiles


def build_features(df: pd.DataFrame, profiles: dict[str, CustomerProfile]) -> pd.DataFrame:
    out = _base_frame(df)
    keys = list(zip(out["hour"], out["is_weekend"]))
    med = np.array([profiles[c].hour_median.get(k, np.nan) if c in profiles else np.nan
                    for c, k in zip(out["customer_id"], keys)])
    scl = np.array([profiles[c].hour_scale.get(k, np.nan) if c in profiles else np.nan
                    for c, k in zip(out["customer_id"], keys)])
    out["same_hour_median_kl"] = med
    out["dev_same_hour_kl"] = out["usage_kl"] - med
    out["z_same_hour"] = out["dev_same_hour_kl"] / scl
    g = out.groupby("customer_id", sort=False)
    w = config.SUSTAINED_MIN_HOURS
    out["mean_dev_6h_kl"] = g["dev_same_hour_kl"].transform(lambda s: s.rolling(w, min_periods=w).mean())
    out["min_dev_6h_kl"] = g["dev_same_hour_kl"].transform(lambda s: s.rolling(w, min_periods=w).min())
    sus = np.array([profiles[c].sustained_scale if c in profiles else np.nan for c in out["customer_id"]])
    out["z_sustained"] = out["mean_dev_6h_kl"] / sus
    return out


def _model_matrix(f: pd.DataFrame) -> np.ndarray:
    x = f[FEATURES].copy()
    for c in ["prev_usage_kl", "mean_24h_kl"]:
        x[c] = x[c].fillna(f["usage_kl"])
    x["mean_dev_6h_kl"] = x["mean_dev_6h_kl"].fillna(x["dev_same_hour_kl"])
    return x.to_numpy(dtype=float)


@dataclass
class Thresholds:
    spike_z: float = 6.0
    sustained_z: float = 3.0
    if_percentile: float = 0.999


class ConsumptionRiskDetector:
    def __init__(self):
        self.profiles: dict[str, CustomerProfile] = {}
        self.models: dict[str, IsolationForest] = {}
        self.thresholds = Thresholds()
        self.model_version = config.MODEL_VERSION

    # ---- training -------------------------------------------------------
    def fit(self, train: pd.DataFrame) -> "ConsumptionRiskDetector":
        self.profiles = fit_profiles(train)
        feats = build_features(train, self.profiles).dropna(subset=["usage_kl"])
        for cid, g in feats.groupby("customer_id"):
            m = IsolationForest(n_estimators=200, contamination="auto", random_state=42)
            x = _model_matrix(g)
            m.fit(x)
            self.models[cid] = m
            self.profiles[cid].train_scores = np.sort(-m.score_samples(x))
        return self

    # ---- scoring --------------------------------------------------------
    def score_frame(self, df: pd.DataFrame) -> pd.DataFrame:
        """Score every row with valid usage. df needs some history before the
        rows of interest for the rolling features to be populated."""
        f = build_features(df, self.profiles)
        f["if_percentile"] = np.nan
        for cid, idx in f.groupby("customer_id").groups.items():
            if cid not in self.models:
                continue
            g = f.loc[idx]
            ok = g["usage_kl"].notna()
            if not ok.any():
                continue
            raw = -self.models[cid].score_samples(_model_matrix(g[ok]))
            ts = self.profiles[cid].train_scores
            f.loc[g[ok].index, "if_percentile"] = np.searchsorted(ts, raw, side="right") / len(ts)
        return self.apply_rules(f, self.thresholds)

    @staticmethod
    def apply_rules(f: pd.DataFrame, t: Thresholds) -> pd.DataFrame:
        f = f.copy()
        valid = f["usage_kl"].notna()
        f["rule_spike"] = valid & (f["z_same_hour"] > t.spike_z)
        f["rule_sustained"] = valid & (f["z_sustained"] > t.sustained_z) & (f["min_dev_6h_kl"] > 0)
        f["rule_isolation_forest"] = valid & (f["if_percentile"] > t.if_percentile)
        f["is_alert"] = f["rule_spike"] | f["rule_sustained"] | f["rule_isolation_forest"]
        # 0-1 risk score: strongest of the three normalised signals.
        f["risk_score"] = np.nanmax(np.vstack([
            np.clip(f["z_same_hour"] / (2 * t.spike_z), 0, 1),
            np.clip(f["z_sustained"] / (2 * t.sustained_z), 0, 1),
            np.clip(f["if_percentile"].fillna(0), 0, 1) ** 20,
        ]), axis=0)
        f["alert_type"] = np.select(
            [f["rule_spike"], f["rule_sustained"], f["rule_isolation_forest"]],
            ["spike", "sustained_elevated_usage", "unusual_pattern"], default="none")
        return f

    def score_latest(self, history: pd.DataFrame) -> dict | None:
        """Online scoring of the newest row of one customer's recent history
        (needs ~30 hours of preceding valid readings for full features)."""
        s = self.score_frame(history)
        last = s.iloc[-1]
        if pd.isna(last["usage_kl"]):
            return None
        return {
            "usage_kl": float(last["usage_kl"]),
            "risk_score": float(last["risk_score"]),
            "is_alert": bool(last["is_alert"]),
            "alert_type": str(last["alert_type"]),
            "reasons": explain(last),
            "evidence": {
                "same_hour_median_kl": _r(last["same_hour_median_kl"]),
                "trailing_24h_mean_kl": _r(last["mean_24h_kl"]),
                "deviation_kl": _r(last["dev_same_hour_kl"]),
                "z_same_hour": _r(last["z_same_hour"]),
                "z_sustained_6h": _r(last["z_sustained"]),
                "isolation_forest_percentile": _r(last["if_percentile"]),
            },
            "model_version": self.model_version,
        }


def _r(x, n=3):
    return None if pd.isna(x) else round(float(x), n)


def explain(row: pd.Series) -> list[str]:
    reasons = []
    if row.get("rule_spike"):
        reasons.append(f"Hourly usage {row['usage_kl']:.2f} kL is {row['z_same_hour']:.1f} robust SDs above "
                       f"this customer's same-hour median ({row['same_hour_median_kl']:.2f} kL)")
    if row.get("rule_sustained"):
        reasons.append(f"Usage elevated above the usual same-hour level for {config.SUSTAINED_MIN_HOURS}+ hours "
                       f"(avg +{row['mean_dev_6h_kl']:.2f} kL/h) - possible leak")
    if row.get("rule_isolation_forest"):
        reasons.append(f"Isolation Forest flags an unusual pattern (top {100 * (1 - row['if_percentile']):.2f}% "
                       f"vs own history)")
    return reasons


# --------------------------------------------------------------------------
# Evaluation and threshold tuning
# --------------------------------------------------------------------------
def alert_episodes(flags: pd.DataFrame, col: str, gap_hours: int) -> pd.DataFrame:
    """Merge consecutive alerts (gap <= gap_hours) per customer into episodes."""
    a = flags[flags[col]][["customer_id", "timestamp_ist"]].sort_values(["customer_id", "timestamp_ist"])
    if a.empty:
        return pd.DataFrame(columns=["customer_id", "start", "end"])
    new = (a["customer_id"] != a["customer_id"].shift()) | \
          (a["timestamp_ist"].diff() > pd.Timedelta(hours=gap_hours))
    a["ep"] = new.cumsum()
    return a.groupby("ep").agg(customer_id=("customer_id", "first"),
                               start=("timestamp_ist", "min"), end=("timestamp_ist", "max")).reset_index(drop=True)


def evaluate(scored: pd.DataFrame, labels: pd.DataFrame) -> dict:
    m = scored.merge(labels, on=["customer_id", "timestamp_ist"], how="inner")
    m = m[m["usage_kl"].notna()]
    y = m["event_label"] != "normal"
    p = m["is_alert"]
    tp, fp, fn = int((y & p).sum()), int((~y & p).sum()), int((y & ~p).sum())
    prec = tp / (tp + fp) if tp + fp else 0.0
    rec = tp / (tp + fn) if tp + fn else 0.0
    f1 = 2 * prec * rec / (prec + rec) if prec + rec else 0.0

    # Event-level recall: a labelled episode is detected if any hour is alerted.
    lab = m[y].sort_values(["customer_id", "timestamp_ist"]).copy()
    new = (lab["customer_id"] != lab["customer_id"].shift()) | \
          (lab["timestamp_ist"].diff() > pd.Timedelta(hours=1)) | \
          (lab["event_label"] != lab["event_label"].shift())
    lab["ep"] = new.cumsum()
    ev = lab.groupby("ep").agg(label=("event_label", "first"), hit=("is_alert", "any"))
    by_type = ev.groupby("label")["hit"].agg(["sum", "count"])

    # False alert episodes per customer-day (episodes touching no true event).
    eps = alert_episodes(m, "is_alert", config.ALERT_MERGE_GAP_HOURS)
    true_times = m[y].groupby("customer_id")["timestamp_ist"].apply(set).to_dict()
    false_eps = 0
    for e in eps.itertuples():
        hours = pd.date_range(e.start, e.end, freq="h")
        if not any(h in true_times.get(e.customer_id, set()) for h in hours):
            false_eps += 1
    cust_days = m.groupby("customer_id")["timestamp_ist"].apply(lambda s: s.dt.normalize().nunique()).sum()

    per_type = {}
    for lbl in ["spike", "simulated_leak"]:
        sub = m[m["event_label"].isin(["normal", lbl])]
        yy = sub["event_label"] == lbl
        per_type[lbl] = {
            "hourly_recall": round(float((yy & sub["is_alert"]).sum() / max(yy.sum(), 1)), 4),
            "events_detected": int(by_type.loc[lbl, "sum"]) if lbl in by_type.index else 0,
            "events_total": int(by_type.loc[lbl, "count"]) if lbl in by_type.index else 0,
        }
    return {
        "hourly_precision": round(prec, 4), "hourly_recall": round(rec, 4), "hourly_f1": round(f1, 4),
        "tp": tp, "fp": fp, "fn": fn,
        "event_recall": round(float(ev["hit"].mean()), 4) if len(ev) else None,
        "alert_episodes": int(len(eps)), "false_alert_episodes": int(false_eps),
        "false_alerts_per_customer_day": round(float(false_eps / max(cust_days, 1)), 4),
        "per_event_type": per_type,
    }


def tune_thresholds(scored_valid: pd.DataFrame, labels: pd.DataFrame) -> tuple[Thresholds, dict]:
    """Grid search on the validation period. Objective: hourly F1 minus a
    penalty for false-alert episodes per customer-day (alert fatigue)."""
    best, best_obj, best_metrics = None, -np.inf, None
    for sz, uz, ip in itertools.product([3, 4, 5, 6, 8], [1.0, 1.5, 2, 2.5, 3], [0.995, 0.999, 1.01]):
        t = Thresholds(sz, uz, ip)
        met = evaluate(ConsumptionRiskDetector.apply_rules(scored_valid, t), labels)
        obj = met["hourly_f1"] + 0.5 * (met["event_recall"] or 0) - 2.0 * met["false_alerts_per_customer_day"]
        if obj > best_obj:
            best, best_obj, best_metrics = t, obj, met
    return best, best_metrics
