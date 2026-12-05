import pytest

from smart_water import billing, data

T = billing.TariffEngine({"C001": billing.Tariff(80, 500)})
# Opening 1000 kL (end of March), closing 1100 kL (end of April) -> 100 kL
BOUNDS = {("C001", "2025-03"): 1000.0, ("C001", "2025-04"): 1100.0}
HISTORY_100 = [100, 98, 103, 101, 99, 100]


def bill(**kw):
    b = dict(bill_id="B1", customer_id="C001", billing_month="2025-04", opening_reading_kl=1000.0,
             closing_reading_kl=1100.0, billed_usage_kl=100.0, rate_inr_per_kl=80, fixed_charge_inr=500,
             draft_amount_inr=8500.0)
    b.update(kw)
    return b


def test_tariff_engine_design_example():
    assert billing.Tariff(80, 500).amount(175) == 14_500       # design section 6


def test_design_example_billing_mismatch_is_held():
    r = billing.validate_bill(bill(draft_amount_inr=12_000), T, BOUNDS, [], HISTORY_100)
    assert r.expected_amount_inr == 8_500
    assert r.decision == "hold" and r.risk_type == "billing_mismatch"
    assert r.error_type == "overcharge"


def test_design_example_high_but_correct_bill_is_consumption_risk():
    bounds = {("C001", "2025-03"): 1000.0, ("C001", "2025-04"): 1200.0}
    r = billing.validate_bill(bill(closing_reading_kl=1200, billed_usage_kl=200, draft_amount_inr=16_500),
                              T, bounds, [], HISTORY_100)
    assert r.expected_amount_inr == 16_500
    assert r.decision == "release_with_consumption_risk"
    assert r.risk_type == "consumption_risk" and r.error_type == "normal"


def test_design_example_normal_bill_passes():
    r = billing.validate_bill(bill(), T, BOUNDS, [], HISTORY_100)
    assert r.decision == "release" and r.error_type == "normal" and r.risk_type is None


@pytest.mark.parametrize("kw,expected", [
    (dict(draft_amount_inr=9_000), "duplicate_fixed_charge"),
    (dict(draft_amount_inr=7_000), "undercharge"),
    (dict(billed_usage_kl=130, draft_amount_inr=10_900), "incorrect_usage"),
    (dict(opening_reading_kl=990), "incorrect_usage"),
    (dict(rate_inr_per_kl=90, draft_amount_inr=9_500), "incorrect_tariff"),
    (dict(customer_id="C999"), "unknown_tariff"),
    (dict(billing_month="2025-06"), "missing_boundary"),
])
def test_error_types(kw, expected):
    r = billing.validate_bill(bill(**kw), T, BOUNDS, [], HISTORY_100)
    assert r.decision == "hold"
    assert r.error_type == expected


def test_rounding_tolerance():
    r = billing.validate_bill(bill(draft_amount_inr=8_500.4), T, BOUNDS, [], HISTORY_100)
    assert r.decision == "release"


def test_duplicate_bill_detected():
    other = {"bill_id": "B0", "customer_id": "C001", "billing_month": "2025-04"}
    r = billing.validate_bill(bill(), T, BOUNDS, [other], HISTORY_100)
    assert r.error_type == "duplicate_bill" and r.decision == "hold"


def test_all_supplied_drafts_against_labels():
    clean, _ = data.load_clean_readings()
    res = billing.validate_all(data.load_bills(), billing.TariffEngine.from_customers(data.load_customers()),
                               billing.boundaries_dict(data.month_end_readings(clean)))
    m = res.merge(data.load_bill_labels(), on="bill_id", suffixes=("", "_label"))
    errors = m["billing_event_label"] != "normal"
    assert (m.loc[errors, "decision"] == "hold").all()               # every error caught
    assert (m.loc[~errors, "decision"] != "hold").all()              # no false holds
    assert (m.loc[errors, "predicted_error"] == m.loc[errors, "billing_event_label"]).all()
    assert (m["expected_amount_inr"] - m["expected_amount_inr_label"]).abs().max() <= 1.0
