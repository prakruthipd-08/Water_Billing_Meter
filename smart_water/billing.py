"""Tariff engine and deterministic draft-bill validation (design section 4B).

Arithmetic is checked first, against *trusted* meter boundaries and tariffs;
the draft amount is never used as the expected amount. A robust statistical
check then flags arithmetically valid but unusual bills as consumption risk.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass, field

import numpy as np
import pandas as pd

from . import config


# --------------------------------------------------------------------------
# Tariff engine
# --------------------------------------------------------------------------
@dataclass(frozen=True)
class Tariff:
    rate_inr_per_kl: float
    fixed_charge_inr: float

    def amount(self, usage_kl: float) -> float:
        return round(usage_kl * self.rate_inr_per_kl + self.fixed_charge_inr, 2)


class TariffEngine:
    def __init__(self, tariffs: dict[str, Tariff]):
        self._t = dict(tariffs)

    @classmethod
    def from_customers(cls, customers: pd.DataFrame) -> "TariffEngine":
        return cls({
            r.customer_id: Tariff(float(r.rate_inr_per_kl), float(r.monthly_fixed_charge_inr))
            for r in customers.itertuples()
        })

    def get(self, customer_id: str) -> Tariff | None:
        return self._t.get(customer_id)

    def amount(self, customer_id: str, usage_kl: float) -> float:
        t = self.get(customer_id)
        if t is None:
            raise KeyError(f"No trusted tariff for {customer_id}")
        return t.amount(usage_kl)


# --------------------------------------------------------------------------
# Validation
# --------------------------------------------------------------------------
ERROR_PRIORITY = [
    "unknown_tariff", "missing_boundary", "duplicate_bill", "incorrect_usage",
    "incorrect_tariff", "duplicate_fixed_charge", "overcharge", "undercharge",
]


@dataclass
class Check:
    name: str
    passed: bool
    detail: str


@dataclass
class BillValidation:
    bill_id: str
    customer_id: str
    billing_month: str
    decision: str                   # hold | release | release_with_consumption_risk
    error_type: str                 # normal or one of ERROR_PRIORITY
    risk_type: str | None           # billing_mismatch | consumption_risk | None
    expected_usage_kl: float | None
    expected_amount_inr: float | None
    draft_amount_inr: float | None
    amount_difference_inr: float | None
    checks: list[Check] = field(default_factory=list)
    reasons: list[str] = field(default_factory=list)
    model_version: str = config.MODEL_VERSION

    def to_dict(self) -> dict:
        d = asdict(self)
        return d


def _prev_month(month: str) -> str:
    return str(pd.Period(month, "M") - 1)


def robust_z(value: float, history: list[float]) -> float | None:
    """Median/MAD z-score; None when history is too short to judge."""
    h = np.asarray([x for x in history if x is not None and np.isfinite(x)], dtype=float)
    if len(h) < 3:
        return None
    med = float(np.median(h))
    mad = float(np.median(np.abs(h - med))) * 1.4826
    scale = max(mad, 0.05 * abs(med), 1e-6)
    return (value - med) / scale


def validate_bill(
    bill: dict,
    tariffs: TariffEngine,
    boundaries: dict[tuple[str, str], float],
    existing_bills: list[dict] | None = None,
    usage_history: list[float] | None = None,
) -> BillValidation:
    """Validate one draft bill.

    bill: dict with bill_id, customer_id, billing_month (YYYY-MM),
          opening_reading_kl, closing_reading_kl, billed_usage_kl,
          rate_inr_per_kl, fixed_charge_inr, draft_amount_inr.
    boundaries: {(customer_id, 'YYYY-MM'): month-end cumulative reading}.
    existing_bills: other drafts already known (for duplicate detection).
    usage_history: this customer's previously validated monthly usages.
    """
    tol_amt, tol_kl = config.AMOUNT_TOLERANCE_INR, config.USAGE_TOLERANCE_KL
    cid, month = bill["customer_id"], str(bill["billing_month"])
    checks: list[Check] = []
    errors: set[str] = set()

    def chk(name, passed, detail, error=None):
        checks.append(Check(name, bool(passed), detail))
        if not passed and error:
            errors.add(error)

    draft_amount = _f(bill.get("draft_amount_inr"))
    billed_usage = _f(bill.get("billed_usage_kl"))

    # 1. Trusted tariff
    tariff = tariffs.get(cid)
    chk("trusted_tariff", tariff is not None,
        "tariff found" if tariff else f"no trusted tariff for {cid}", "unknown_tariff")

    # 2. Duplicate draft for the same customer and cycle
    dups = [b["bill_id"] for b in (existing_bills or [])
            if b["customer_id"] == cid and str(b["billing_month"]) == month and b["bill_id"] != bill["bill_id"]]
    chk("duplicate_bill", not dups, "unique for cycle" if not dups else f"duplicates: {dups}", "duplicate_bill")

    # 3. Cycle boundaries from trusted meter readings
    opening = boundaries.get((cid, _prev_month(month)))
    closing = boundaries.get((cid, month))
    have_bounds = opening is not None and closing is not None and np.isfinite(opening) and np.isfinite(closing)
    chk("cycle_boundaries", have_bounds,
        f"trusted opening={opening}, closing={closing}" if have_bounds else "missing trusted boundary reading",
        "missing_boundary")

    expected_usage = expected_amount = None
    if have_bounds:
        expected_usage = round(closing - opening, 3)
        chk("opening_reading",
            abs(_f(bill.get("opening_reading_kl"), np.nan) - opening) <= tol_kl,
            f"draft {bill.get('opening_reading_kl')} vs trusted {opening}", "incorrect_usage")
        chk("closing_reading",
            abs(_f(bill.get("closing_reading_kl"), np.nan) - closing) <= tol_kl,
            f"draft {bill.get('closing_reading_kl')} vs trusted {closing}", "incorrect_usage")
        chk("negative_usage", expected_usage >= 0, f"usage {expected_usage} kL", "incorrect_usage")
        chk("billed_usage", abs(billed_usage - expected_usage) <= tol_kl,
            f"billed {billed_usage} kL vs metered {expected_usage} kL", "incorrect_usage")

    if tariff is not None:
        chk("tariff_rate", abs(_f(bill.get("rate_inr_per_kl"), np.nan) - tariff.rate_inr_per_kl) <= 1e-6,
            f"draft rate {bill.get('rate_inr_per_kl')} vs trusted {tariff.rate_inr_per_kl}", "incorrect_tariff")
        chk("fixed_charge", abs(_f(bill.get("fixed_charge_inr"), np.nan) - tariff.fixed_charge_inr) <= 1e-6,
            f"draft fixed {bill.get('fixed_charge_inr')} vs trusted {tariff.fixed_charge_inr}", "incorrect_tariff")

    diff = None
    if tariff is not None and expected_usage is not None:
        expected_amount = tariff.amount(expected_usage)
        diff = round(draft_amount - expected_amount, 2)
        ok = abs(diff) <= tol_amt
        if ok:
            err = None
        elif "incorrect_usage" in errors:
            err = "incorrect_usage"
        elif abs(diff - tariff.fixed_charge_inr) <= tol_amt:
            err = "duplicate_fixed_charge"
        else:
            err = "overcharge" if diff > 0 else "undercharge"
        chk("amount", ok, f"draft INR {draft_amount:,.2f} vs expected INR {expected_amount:,.2f} "
                          f"(diff {diff:+,.2f})", err)

    error_type = next((e for e in ERROR_PRIORITY if e in errors), "normal")
    reasons = [c.detail for c in checks if not c.passed]

    if error_type != "normal":
        decision, risk_type = "hold", "billing_mismatch"
    else:
        decision, risk_type = "release", None
        z = robust_z(expected_usage, usage_history or [])
        unusual = z is not None and abs(z) >= config.UNUSUAL_USAGE_ROBUST_Z
        checks.append(Check("usage_pattern", not unusual,
                            "no history" if z is None else f"robust z = {z:.2f} vs own history"))
        if unusual:
            decision, risk_type = "release_with_consumption_risk", "consumption_risk"
            med = float(np.median(usage_history))
            reasons.append(f"usage {expected_usage:.1f} kL is unusually {'high' if z > 0 else 'low'} vs usual {med:.1f} kL "
                           f"(robust z {z:.1f}); investigate meter/usage, do not change bill")

    return BillValidation(
        bill_id=bill["bill_id"], customer_id=cid, billing_month=month, decision=decision,
        error_type=error_type, risk_type=risk_type, expected_usage_kl=expected_usage,
        expected_amount_inr=expected_amount, draft_amount_inr=draft_amount,
        amount_difference_inr=diff, checks=checks, reasons=reasons,
    )


def _f(x, default=0.0) -> float:
    try:
        v = float(x)
        return v if np.isfinite(v) else default
    except (TypeError, ValueError):
        return default


def boundaries_dict(month_end: pd.DataFrame) -> dict[tuple[str, str], float]:
    return {(r.customer_id, str(r.month)): float(r.boundary_reading_kl)
            for r in month_end.itertuples() if pd.notna(r.boundary_reading_kl)}


def usage_history(boundary_of, customer_id: str, month: str, months: int = 12) -> list[float]:
    """Monthly usage from *trusted* meter boundaries for the cycles before
    `month` (never from draft bills, which may themselves be wrong).
    boundary_of(customer_id, 'YYYY-MM') -> reading or None."""
    hist, per = [], pd.Period(month, "M")
    for k in range(1, months + 1):
        a, b = boundary_of(customer_id, str(per - k - 1)), boundary_of(customer_id, str(per - k))
        if a is not None and b is not None:
            hist.append(round(b - a, 3))
    return hist


def validate_all(bills: pd.DataFrame, tariffs: TariffEngine, boundaries: dict) -> pd.DataFrame:
    """Batch-validate drafts in draft order (same logic as the live service)."""
    rows, seen = [], []
    lookup = lambda c, m: boundaries.get((c, m))  # noqa: E731
    for b in bills.sort_values("draft_created_at_ist").to_dict("records"):
        res = validate_bill(b, tariffs, boundaries, seen,
                            usage_history(lookup, b["customer_id"], str(b["billing_month"])))
        seen.append(b)
        rows.append({
            "bill_id": res.bill_id, "customer_id": res.customer_id, "billing_month": res.billing_month,
            "decision": res.decision, "predicted_error": res.error_type, "risk_type": res.risk_type,
            "expected_usage_kl": res.expected_usage_kl, "expected_amount_inr": res.expected_amount_inr,
            "draft_amount_inr": res.draft_amount_inr, "difference_inr": res.amount_difference_inr,
            "reasons": " | ".join(res.reasons),
        })
    return pd.DataFrame(rows)
