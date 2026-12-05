import numpy as np
import pandas as pd

from smart_water import data


def test_supplied_files_match_design_eda():
    raw = data.load_raw_readings()
    assert len(raw) == 105_150
    assert raw.duplicated().sum() == 30
    assert raw["meter_reading_kl"].isna().sum() == 216
    labels = data.load_anomaly_labels()["event_label"].value_counts()
    assert labels.to_dict() == {"normal": 102_816, "simulated_leak": 2_160, "spike": 144}
    assert data.load_bill_labels()["billing_event_label"].value_counts()["normal"] == 115
    assert len(data.load_complaints()) == 600


def test_clean_readings_removes_duplicates_and_computes_usage():
    clean, rep = data.load_clean_readings()
    assert rep.exact_duplicates_removed == 30
    assert rep.missing_readings == 216
    assert len(clean) == 105_120                     # one row per customer-hour
    assert not clean.duplicated(["customer_id", "timestamp_ist"]).any()
    assert (clean["usage_kl"].dropna() >= 0).all()


def _toy():
    cust = pd.DataFrame({"customer_id": ["C001"], "customer_type": ["Hotel"],
                         "rate_inr_per_kl": [80], "monthly_fixed_charge_inr": [500]})
    ts = pd.to_datetime(["2025-01-01 00:00", "2025-01-01 01:00", "2025-01-01 01:00",
                         "2025-01-01 02:00", "2025-01-01 04:00", "2025-01-01 05:00"])
    raw = pd.DataFrame({"customer_id": ["C001"] * 5 + ["C999"], "timestamp_ist": ts,
                        "meter_reading_kl": [10.0, 11.0, 11.5, 10.5, 12.0, 1.0]})
    return raw, cust


def test_conflicts_quarantined_negative_and_gaps_flagged():
    raw, cust = _toy()
    clean, rep = data.clean_readings(raw, cust)
    assert rep.invalid_customer_rows == 1
    assert rep.conflicting_quarantined == 2          # 01:00 has two different values
    assert set(rep.quarantine["reason"]) == {"unknown_customer", "conflicting_reading"}
    # 00:00 -> 02:00 is a gap (01:00 quarantined) and 02:00 -> 04:00 is a gap
    assert clean["missing_interval"].sum() == 2
    assert clean["usage_kl"].notna().sum() == 0


def test_negative_usage_flagged():
    cust = _toy()[1]
    raw = pd.DataFrame({"customer_id": ["C001"] * 3,
                        "timestamp_ist": pd.date_range("2025-01-01", periods=3, freq="h"),
                        "meter_reading_kl": [10.0, 9.0, 9.5]})
    clean, rep = data.clean_readings(raw, cust)
    assert rep.negative_usage_flags == 1
    assert np.isclose(clean["usage_kl"].iloc[2], 0.5)


def test_month_end_boundaries_match_bill_openings():
    clean, _ = data.load_clean_readings()
    b = data.month_end_readings(clean)
    v = b[(b.customer_id == "C001") & (b.month.astype(str) == "2025-01")]["boundary_reading_kl"].iloc[0]
    assert np.isclose(v, 1867.977)                   # = B0001 opening reading


def test_complaint_text_normalisation_keeps_codes_and_negation():
    t = data.normalize_complaint_text("Hi, the portal does NOT load, ERR-504. Mail me at a.b@x.com or +91 98765 43210")
    assert "not" in t and "err-504" in t
    assert "[email]" in t and "[phone]" in t and "@" not in t


def test_complaints_deduped_by_ticket_id_only():
    df = pd.DataFrame({"complaint_id": ["Q1", "Q2", "Q1"], "complaint_text": ["same", "same", "same"]})
    assert data.dedupe_complaints(df)["complaint_id"].tolist() == ["Q1", "Q2"]
