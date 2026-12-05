"""Daily usage forecasting and month-end bill estimation (design section 6).

Baseline: seasonal naive (same weekday last week).
Challenger: pooled XGBoost with customer ID/type as categorical features.
The simpler baseline is kept when XGBoost does not beat it on validation.
Multi-day forecasts are recursive: earlier *predictions* feed later lags.
"""

from __future__ import annotations

import warnings
from dataclasses import dataclass, field

import numpy as np
import pandas as pd

from . import config
from .billing import TariffEngine

try:  # XGBoost needs libomp on macOS; fall back to sklearn if unavailable.
    from xgboost import XGBRegressor
    HAVE_XGB = True
except Exception:  # pragma: no cover
    from sklearn.ensemble import HistGradientBoostingRegressor
    HAVE_XGB = False

FEATURES = ["lag_1", "lag_7", "lag_14", "roll7_mean", "weekday", "month", "customer_id", "customer_type"]


def make_features(daily: pd.DataFrame, customers: pd.DataFrame) -> pd.DataFrame:
    """daily: customer_id, date, usage_kl (one row per customer-day)."""
    d = daily.sort_values(["customer_id", "date"]).copy()
    g = d.groupby("customer_id")["usage_kl"]
    d["lag_1"] = g.shift(1)
    d["lag_7"] = g.shift(7)
    d["lag_14"] = g.shift(14)
    d["roll7_mean"] = g.transform(lambda s: s.shift(1).rolling(7, min_periods=4).mean())
    d["weekday"] = d["date"].dt.dayofweek
    d["month"] = d["date"].dt.month
    d = d.merge(customers[["customer_id", "customer_type"]], on="customer_id", how="left")
    cats = sorted(customers["customer_id"]), sorted(customers["customer_type"].unique())
    d["customer_id"] = pd.Categorical(d["customer_id"], categories=cats[0])
    d["customer_type"] = pd.Categorical(d["customer_type"], categories=cats[1])
    return d


def seasonal_naive(row: pd.Series) -> float:
    v = row["lag_7"]
    return float(v) if pd.notna(v) else float(row["roll7_mean"]) if pd.notna(row["roll7_mean"]) else np.nan


def wape(actual, pred) -> float:
    a, p = np.asarray(actual, float), np.asarray(pred, float)
    return float(np.abs(a - p).sum() / max(np.abs(a).sum(), 1e-9))


@dataclass
class UsageForecaster:
    customers: pd.DataFrame
    model: object = None
    chosen: str = "seasonal_naive"
    remaining_rel_err_q: tuple = (-0.1, 0.1)     # p10, p90 relative error of remaining-usage forecast
    metrics: dict = field(default_factory=dict)
    model_version: str = config.MODEL_VERSION

    # ---- training -------------------------------------------------------
    def _new_model(self):
        if HAVE_XGB:
            return XGBRegressor(n_estimators=400, max_depth=4, learning_rate=0.05, subsample=0.9,
                                colsample_bytree=0.9, enable_categorical=True, tree_method="hist",
                                random_state=42)
        return HistGradientBoostingRegressor(max_iter=400, learning_rate=0.05,
                                             categorical_features="from_dtype", random_state=42)

    def fit_model(self, daily: pd.DataFrame, end: str) -> None:
        """Fit on complete days up to `end` (preprocessing uses training rows only)."""
        f = make_features(daily, self.customers)
        tr = f[(f["date"] <= end) & f["is_complete"] & f["usage_kl"].notna() & f["lag_1"].notna()]
        self.model = self._new_model()
        with warnings.catch_warnings():
            warnings.simplefilter("ignore")
            self.model.fit(tr[FEATURES], tr["usage_kl"])

    # ---- recursive forecasting -----------------------------------------
    def forecast(self, daily: pd.DataFrame, customer_id: str, origin, horizon: int,
                 method: str | None = None) -> pd.DataFrame:
        """Forecast days origin+1 .. origin+horizon using only data <= origin."""
        method = method or self.chosen
        origin = pd.Timestamp(origin).normalize()
        hist = daily[(daily["customer_id"] == customer_id) & (daily["date"] <= origin)][["customer_id", "date", "usage_kl"]]
        hist = hist.sort_values("date").tail(40).copy()
        out = []
        for h in range(1, horizon + 1):
            day = origin + pd.Timedelta(days=h)
            frame = pd.concat([hist, pd.DataFrame({"customer_id": [customer_id], "date": [day], "usage_kl": [np.nan]})])
            row = make_features(frame, self.customers).iloc[[-1]]
            if method == "xgboost" and self.model is not None:
                pred = float(self.model.predict(row[FEATURES])[0])
            else:
                pred = seasonal_naive(row.iloc[0])
            pred = max(pred, 0.0) if np.isfinite(pred) else 0.0
            out.append({"date": day, "predicted_kl": round(pred, 3), "horizon": h})
            hist = pd.concat([hist, pd.DataFrame({"customer_id": [customer_id], "date": [day], "usage_kl": [pred]})])
        return pd.DataFrame(out)

    # ---- evaluation -----------------------------------------------------
    def backtest(self, daily: pd.DataFrame, start: str, end: str, horizon: int = 7,
                 step_days: int = 7) -> dict:
        origins = pd.date_range(pd.Timestamp(start) - pd.Timedelta(days=1),
                                pd.Timestamp(end) - pd.Timedelta(days=horizon), freq=f"{step_days}D")
        actual = daily.set_index(["customer_id", "date"])
        rows = []
        for o in origins:
            for cid in self.customers["customer_id"]:
                for method in ("seasonal_naive", "xgboost"):
                    fc = self.forecast(daily, cid, o, horizon, method)
                    for r in fc.itertuples():
                        key = (cid, r.date)
                        if key in actual.index and bool(actual.loc[key, "is_complete"]):
                            rows.append({"origin": o, "customer_id": cid, "method": method, "horizon": r.horizon,
                                         "actual": float(actual.loc[key, "usage_kl"]), "pred": r.predicted_kl})
        bt = pd.DataFrame(rows)
        res = {"origins": len(origins), "horizon_days": horizon}
        for method, g in bt.groupby("method"):
            res[method] = {"MAE_kl": round(float((g["actual"] - g["pred"]).abs().mean()), 3),
                           "WAPE": round(wape(g["actual"], g["pred"]), 4), "n_days": int(len(g))}
        return res

    def month_end_backtest(self, daily: pd.DataFrame, clean: pd.DataFrame, months: list[str],
                           days_into_month=(7, 14, 21), tariffs: TariffEngine | None = None) -> pd.DataFrame:
        rows = []
        for m in months:
            per = pd.Period(m, "M")
            for d in days_into_month:
                as_of = per.start_time + pd.Timedelta(days=d - 1)
                for cid in self.customers["customer_id"]:
                    est = self.estimate_month(daily, clean, cid, as_of, tariffs, with_interval=False)
                    actual_total = _month_total(clean, cid, per)
                    if est is None or actual_total is None:
                        continue
                    rows.append({"month": m, "as_of_day": d, "customer_id": cid,
                                 "estimate_kl": est["estimated_month_usage_kl"], "actual_kl": actual_total,
                                 "mtd_kl": est["month_to_date_kl"],
                                 "pred_remaining_kl": est["predicted_remaining_kl"]})
        return pd.DataFrame(rows)

    def calibrate_interval(self, me: pd.DataFrame) -> None:
        act_rem = me["actual_kl"] - me["mtd_kl"]
        rel = (me["pred_remaining_kl"] - act_rem) / me["pred_remaining_kl"].clip(lower=1e-6)
        self.remaining_rel_err_q = (float(rel.quantile(0.1)), float(rel.quantile(0.9)))

    # ---- bill estimate --------------------------------------------------
    def estimate_month(self, daily: pd.DataFrame, clean: pd.DataFrame, customer_id: str, as_of,
                       tariffs: TariffEngine | None = None, with_interval: bool = True) -> dict | None:
        """Estimated monthly usage = actual month-to-date + predicted remaining days."""
        as_of = pd.Timestamp(as_of).normalize()
        per = as_of.to_period("M")
        opening = _boundary(clean, customer_id, per - 1)
        cut = as_of + pd.Timedelta(hours=23)
        c = clean[(clean["customer_id"] == customer_id) & (clean["timestamp_ist"] <= cut)
                  & clean["meter_reading_kl"].notna()]
        if opening is None or c.empty:
            return None
        latest = c.iloc[-1]
        mtd = max(float(latest["meter_reading_kl"]) - opening, 0.0)
        remaining = (per.end_time.normalize() - as_of).days
        fc = self.forecast(daily, customer_id, as_of, remaining) if remaining > 0 else pd.DataFrame(
            columns=["date", "predicted_kl", "horizon"])
        pred_rem = float(fc["predicted_kl"].sum()) if len(fc) else 0.0
        est = mtd + pred_rem
        out = {
            "customer_id": customer_id, "billing_month": str(per), "estimate_date": str(as_of.date()),
            "latest_reading_at": str(latest["timestamp_ist"]), "month_to_date_kl": round(mtd, 3),
            "remaining_days": int(remaining), "predicted_remaining_kl": round(pred_rem, 3),
            "estimated_month_usage_kl": round(est, 3), "method": self.chosen,
            "model_version": self.model_version,
            "disclaimer": "Estimate only - not an issued bill.",
        }
        if with_interval:
            lo_q, hi_q = self.remaining_rel_err_q
            lo, hi = mtd + pred_rem * (1 - hi_q), mtd + pred_rem * (1 - lo_q)
            out["usage_interval_kl"] = [round(max(lo, mtd), 3), round(hi, 3)]
        if tariffs is not None and tariffs.get(customer_id) is not None:
            t = tariffs.get(customer_id)
            out["tariff"] = {"rate_inr_per_kl": t.rate_inr_per_kl, "fixed_charge_inr": t.fixed_charge_inr}
            out["estimated_bill_inr"] = t.amount(est)
            if with_interval:
                out["bill_interval_inr"] = [t.amount(v) for v in out["usage_interval_kl"]]
        return out


def _boundary(clean: pd.DataFrame, customer_id: str, period: pd.Period) -> float | None:
    ts = period.end_time.normalize() + pd.Timedelta(hours=23)
    r = clean[(clean["customer_id"] == customer_id) & (clean["timestamp_ist"] == ts)]["meter_reading_kl"]
    return float(r.iloc[0]) if len(r) and pd.notna(r.iloc[0]) else None


def _month_total(clean, customer_id, period) -> float | None:
    a, b = _boundary(clean, customer_id, period - 1), _boundary(clean, customer_id, period)
    return None if a is None or b is None else round(b - a, 3)
