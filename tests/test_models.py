import joblib
import pandas as pd

from smart_water import config, data


def complaint_model():
    return joblib.load(config.MODELS_DIR / "complaint_model.joblib")


def test_design_routing_examples():
    m = complaint_model()
    assert m.route("Invoice PDF fails to open").team == "IT support"
    assert m.route("Download invoice gives an error").team == "IT support"
    assert m.route("My invoice total is incorrect").team == "Billing"
    assert m.route("The meter reading looks wrong").team == "Meter operations"


def test_low_confidence_and_urgent_go_to_manual_triage():
    m = complaint_model()
    assert m.route("asdf qwerty").needs_manual_triage
    r = m.route("There is a burst pipe flooding the road")
    assert r.urgent and r.needs_manual_triage


def test_design_grouping_example():
    """Two invoice-download tickets -> same candidate incident; the billing
    ticket -> separate case."""
    m = complaint_model()
    m.min_group_size = 2
    t0 = pd.Timestamp("2025-06-01 10:00")
    df = pd.DataFrame({
        "complaint_id": ["A", "B", "C"],
        "created_at_ist": [t0, t0 + pd.Timedelta(minutes=20), t0 + pd.Timedelta(minutes=40)],
        "complaint_text": ["Invoice PDF fails to open", "Download invoice gives an error",
                           "My invoice total is incorrect"],
    })
    df["category"] = m.predict_proba(df["complaint_text"].tolist()).idxmax(axis=1).values
    g = m.group(df)
    assert g["A"] is not None and g["A"] == g["B"]
    assert g["C"] is None


def test_shared_error_code_links_tickets():
    m = complaint_model()
    sim = m.similarity(["Payment page shows ERR-504"], ["Cannot open account, error 504"])
    assert sim[0, 0] == 1.0


def test_consumption_detector_flags_injected_spike():
    det = joblib.load(config.MODELS_DIR / "consumption_detector.joblib")
    clean, _ = data.load_clean_readings()
    h = clean[(clean.customer_id == "C002") & (clean.timestamp_ist >= "2025-11-19")
              & (clean.timestamp_ist < "2025-11-20 03:00")][["customer_id", "timestamp_ist", "usage_kl"]].copy()
    normal = det.score_latest(h)
    h.loc[h.index[-1], "usage_kl"] = 6.0          # office at 3 a.m. normally ~0.03 kL
    spiky = det.score_latest(h)
    assert spiky["is_alert"] and spiky["alert_type"] == "spike"
    assert spiky["risk_score"] > normal["risk_score"]
    assert spiky["reasons"]


def test_forecaster_estimate_is_consistent():
    from smart_water.billing import TariffEngine
    fc = joblib.load(config.MODELS_DIR / "forecaster.joblib")
    clean, _ = data.load_clean_readings()
    daily = data.daily_usage(clean)
    est = fc.estimate_month(daily, clean, "C001", "2025-12-15", TariffEngine.from_customers(data.load_customers()))
    assert est["remaining_days"] == 16
    assert abs(est["estimated_month_usage_kl"] - est["month_to_date_kl"] - est["predicted_remaining_kl"]) < 1e-2
    assert abs(est["estimated_bill_inr"] - (est["estimated_month_usage_kl"] * 80 + 500)) < 0.05
    lo, hi = est["usage_interval_kl"]
    assert lo <= est["estimated_month_usage_kl"] <= hi
