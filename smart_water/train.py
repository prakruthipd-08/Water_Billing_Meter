"""End-to-end training & evaluation pipeline, following the design's build order:

1. load and validate CSVs        2. EDA
3. deterministic bill checks     4. Isolation Forest + rules
5. complaint classifier + incident suggestions
6. forecasting + tariff estimation
Artifacts -> models/, metrics -> reports/metrics.json.

Run:  python -m smart_water.train
"""

from __future__ import annotations

import json
import time

import joblib
import pandas as pd

from . import anomaly, billing, complaints, config, data, eda, forecasting


def log(msg: str) -> None:
    print(f"[{time.strftime('%H:%M:%S')}] {msg}", flush=True)


def main(skip_eda: bool = False) -> dict:
    config.MODELS_DIR.mkdir(parents=True, exist_ok=True)
    config.REPORTS_DIR.mkdir(parents=True, exist_ok=True)
    metrics: dict = {"model_version": config.MODEL_VERSION,
                     "splits": {"train_end": config.TRAIN_END, "valid_end": config.VALID_END,
                                "complaint_train_end": config.COMPLAINT_TRAIN_END}}

    # 1. Load + validate ---------------------------------------------------
    log("1/6 Loading and validating CSVs")
    customers = data.load_customers()
    clean, rep = data.load_clean_readings()
    metrics["data_quality"] = rep.as_dict()
    log(f"    {rep.as_dict()}")

    # 2. EDA ---------------------------------------------------------------
    if not skip_eda:
        log("2/6 Running EDA (figures -> reports/figures)")
        metrics["eda"] = eda.run_eda()

    # 3. Deterministic bill checks ----------------------------------------
    log("3/6 Validating draft bills against trusted readings and tariffs")
    tariffs = billing.TariffEngine.from_customers(customers)
    bounds = billing.boundaries_dict(data.month_end_readings(clean))
    bills = data.load_bills()
    res = billing.validate_all(bills, tariffs, bounds)
    res.to_csv(config.REPORTS_DIR / "bill_validation.csv", index=False)
    lab = data.load_bill_labels()  # evaluation only
    ev = res.merge(lab, on="bill_id", suffixes=("", "_label"))
    y_err = ev["billing_event_label"] != "normal"
    held = ev["decision"] == "hold"
    metrics["billing"] = {
        "drafts": int(len(ev)),
        "labelled_errors": int(y_err.sum()),
        "held": int(held.sum()),
        "draft_error_detection_rate": round(float((held & y_err).sum() / max(y_err.sum(), 1)), 4),
        "false_holds": int((held & ~y_err).sum()),
        "error_type_accuracy_on_errors": round(float(
            (ev.loc[y_err, "predicted_error"] == ev.loc[y_err, "billing_event_label"]).mean()), 4),
        "expected_amount_matches_label": int((ev["expected_amount_inr"] - ev["expected_amount_inr_label"])
                                             .abs().le(config.AMOUNT_TOLERANCE_INR).sum()),
        "consumption_risk_flags": int((ev["decision"] == "release_with_consumption_risk").sum()),
        "confusion": pd.crosstab(ev["billing_event_label"], ev["predicted_error"]).to_dict(),
    }
    log(f"    detection rate {metrics['billing']['draft_error_detection_rate']}, "
        f"false holds {metrics['billing']['false_holds']}")

    # 4. Consumption risk -------------------------------------------------
    log("4/6 Training per-customer Isolation Forest + rules (train Jan-Aug, tune Sep-Oct, test Nov-Dec)")
    alabels = data.load_anomaly_labels()
    det = anomaly.ConsumptionRiskDetector().fit(clean[clean["timestamp_ist"] <= config.TRAIN_END])
    scored = det.score_frame(clean)
    valid = scored[(scored["timestamp_ist"] > config.TRAIN_END) & (scored["timestamp_ist"] <= config.VALID_END)]
    test = scored[scored["timestamp_ist"] > config.VALID_END]
    det.thresholds, val_m = anomaly.tune_thresholds(valid, alabels)
    test_m = anomaly.evaluate(anomaly.ConsumptionRiskDetector.apply_rules(test, det.thresholds), alabels)
    metrics["consumption_risk"] = {"thresholds": det.thresholds.__dict__, "validation": val_m, "test": test_m}
    joblib.dump(det, config.MODELS_DIR / "consumption_detector.joblib")
    log(f"    test precision {test_m['hourly_precision']} recall {test_m['hourly_recall']} "
        f"event recall {test_m['event_recall']} false alerts/cust-day {test_m['false_alerts_per_customer_day']}")

    # 5. Complaints --------------------------------------------------------
    log("5/6 Training complaint classifier and tuning incident grouping")
    comp = data.dedupe_complaints(data.load_complaints())
    clab = data.load_complaint_labels()
    c = comp.merge(clab, on="complaint_id")
    tr, te = c[c["created_at_ist"] <= config.COMPLAINT_TRAIN_END], c[c["created_at_ist"] > config.COMPLAINT_TRAIN_END]
    eval_model = complaints.ComplaintModel().fit(tr["complaint_text"].tolist(), tr["category_label"].tolist())
    proba = eval_model.predict_proba(te["complaint_text"].tolist())
    pred = proba.idxmax(axis=1).values
    cls_m = complaints.classification_metrics(te["category_label"], pred)
    cls_m["routing_accuracy"] = round(float((pd.Series(pred).map(config.CATEGORY_TO_TEAM).values
                                             == te["routing_team"].values).mean()), 4)
    cls_m["manual_triage_rate"] = round(float((proba.max(axis=1) < config.MIN_CONFIDENCE).mean()), 4)
    cls_m["train_size"], cls_m["test_size"] = int(len(tr)), int(len(te))

    # Final model: refit on all labelled tickets for serving.
    model = complaints.ComplaintModel().fit(c["complaint_text"].tolist(), c["category_label"].tolist())
    gdf = c.assign(category=model.predict_proba(c["complaint_text"].tolist()).idxmax(axis=1).values)
    gdf = gdf.set_index("complaint_id", drop=False)
    truth = c.set_index("complaint_id")["incident_label"]
    model.similarity_threshold, curve = complaints.tune_similarity(model, gdf, truth)
    grp_m = complaints.pairwise_grouping_metrics(model.group(gdf), truth)
    metrics["complaints"] = {
        "classification_test": cls_m,
        "grouping": {**grp_m, "similarity_threshold": model.similarity_threshold,
                     "window_hours": model.window_hours, "min_group_size": model.min_group_size,
                     "threshold_curve": curve,
                     "note": "Only one labelled incident exists; threshold tuned on it (demo, optimistic)."},
    }
    joblib.dump(model, config.MODELS_DIR / "complaint_model.joblib")
    log(f"    macro F1 {cls_m['macro_f1']}, grouping pairwise P/R "
        f"{grp_m['pairwise_precision']}/{grp_m['pairwise_recall']} @ thr {model.similarity_threshold}")

    # 6. Forecasting -------------------------------------------------------
    log("6/6 Forecasting: seasonal naive vs pooled XGBoost (backtests)")
    daily = data.daily_usage(clean)
    fc = forecasting.UsageForecaster(customers)
    fc.fit_model(daily, config.TRAIN_END)
    val_bt = fc.backtest(daily, "2025-09-01", "2025-10-31")
    xgb_better = val_bt["xgboost"]["WAPE"] < val_bt["seasonal_naive"]["WAPE"]
    fc.chosen = "xgboost" if xgb_better else "seasonal_naive"
    fc.fit_model(daily, config.VALID_END)          # refit on train+validation for test/serving
    me_val = fc.month_end_backtest(daily, clean, ["2025-09", "2025-10"], tariffs=tariffs)
    fc.calibrate_interval(me_val)
    test_bt = fc.backtest(daily, "2025-11-01", "2025-12-31")
    me_test = fc.month_end_backtest(daily, clean, ["2025-11", "2025-12"], tariffs=tariffs)
    act_rem = me_test["actual_kl"] - me_test["mtd_kl"]
    lo_q, hi_q = fc.remaining_rel_err_q
    lo = me_test["mtd_kl"] + me_test["pred_remaining_kl"] * (1 - hi_q)
    hi = me_test["mtd_kl"] + me_test["pred_remaining_kl"] * (1 - lo_q)
    me_metrics = {
        "MAE_kl": round(float((me_test["estimate_kl"] - me_test["actual_kl"]).abs().mean()), 3),
        "WAPE": round(forecasting.wape(me_test["actual_kl"], me_test["estimate_kl"]), 4),
        "remaining_usage_WAPE": round(forecasting.wape(act_rem, me_test["pred_remaining_kl"]), 4),
        "interval_coverage": round(float(((me_test["actual_kl"] >= lo) & (me_test["actual_kl"] <= hi)).mean()), 4),
        "by_as_of_day": {int(d): round(forecasting.wape(g["actual_kl"], g["estimate_kl"]), 4)
                         for d, g in me_test.groupby("as_of_day")},
    }
    fc.metrics = {"validation_7day": val_bt, "test_7day": test_bt, "month_end_test": me_metrics}
    metrics["forecasting"] = {**fc.metrics, "chosen_model": fc.chosen, "xgboost_available": forecasting.HAVE_XGB,
                              "remaining_rel_err_q": fc.remaining_rel_err_q}
    joblib.dump(fc, config.MODELS_DIR / "forecaster.joblib")
    log(f"    chosen {fc.chosen}; test 7-day WAPE naive {test_bt['seasonal_naive']['WAPE']} "
        f"xgb {test_bt['xgboost']['WAPE']}; month-end WAPE {me_metrics['WAPE']}")

    (config.REPORTS_DIR / "metrics.json").write_text(json.dumps(metrics, indent=2, default=str))
    log("Done. Artifacts in models/, metrics in reports/metrics.json")
    return metrics


if __name__ == "__main__":
    import sys
    main(skip_eda="--skip-eda" in sys.argv)
