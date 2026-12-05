"""Load, validate and preprocess the supplied CSV files (design section 3).

Label files are loaded by separate functions and are never merged into model
inputs here; training/evaluation code joins them explicitly.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import Path

import numpy as np
import pandas as pd

from . import config

CUSTOMER_ID_RE = re.compile(r"^C\d{3}$")


# --------------------------------------------------------------------------
# Raw loaders
# --------------------------------------------------------------------------
def _read(name: str, data_dir: Path | None = None, **kw) -> pd.DataFrame:
    path = Path(data_dir or config.DATA_DIR) / name
    if not path.exists():
        raise FileNotFoundError(f"Missing data file: {path}")
    return pd.read_csv(path, **kw)


def load_customers(data_dir=None) -> pd.DataFrame:
    df = _read("water_customers.csv", data_dir)
    bad = ~df["customer_id"].astype(str).str.match(CUSTOMER_ID_RE)
    if bad.any():
        raise ValueError(f"Invalid customer ids: {df.loc[bad, 'customer_id'].tolist()}")
    if df["customer_id"].duplicated().any():
        raise ValueError("Duplicate customer ids in tariff table")
    return df


def load_raw_readings(data_dir=None) -> pd.DataFrame:
    df = _read("water_meter_readings.csv", data_dir)
    df["timestamp_ist"] = pd.to_datetime(df["timestamp_ist"], format="%Y-%m-%d %H:%M:%S")
    return df


def load_bills(data_dir=None) -> pd.DataFrame:
    df = _read("water_bills.csv", data_dir)
    df["draft_created_at_ist"] = pd.to_datetime(df["draft_created_at_ist"])
    return df


def load_complaints(data_dir=None) -> pd.DataFrame:
    df = _read("water_complaints.csv", data_dir, dtype={"bill_id": "string"})
    df["created_at_ist"] = pd.to_datetime(df["created_at_ist"])
    return df


# Label files: evaluation / training targets only.
def load_anomaly_labels(data_dir=None) -> pd.DataFrame:
    df = _read("water_anomaly_labels.csv", data_dir)
    df["timestamp_ist"] = pd.to_datetime(df["timestamp_ist"])
    return df


def load_bill_labels(data_dir=None) -> pd.DataFrame:
    return _read("water_bill_labels.csv", data_dir)


def load_complaint_labels(data_dir=None) -> pd.DataFrame:
    return _read("water_complaint_labels.csv", data_dir)


# --------------------------------------------------------------------------
# Meter preprocessing
# --------------------------------------------------------------------------
@dataclass
class CleaningReport:
    raw_rows: int = 0
    exact_duplicates_removed: int = 0
    conflicting_quarantined: int = 0
    invalid_customer_rows: int = 0
    missing_readings: int = 0
    negative_usage_flags: int = 0
    missing_interval_flags: int = 0
    clean_rows: int = 0
    quarantine: pd.DataFrame = field(default_factory=pd.DataFrame, repr=False)

    def as_dict(self) -> dict:
        return {k: v for k, v in self.__dict__.items() if k != "quarantine"}


def clean_readings(raw: pd.DataFrame, customers: pd.DataFrame) -> tuple[pd.DataFrame, CleaningReport]:
    """Steps 1-4 of the design: validate, dedupe, quarantine, sort, compute usage.

    Returns one row per (customer, hour) with columns
    customer_id, timestamp_ist, meter_reading_kl, usage_kl, usage_valid,
    negative_usage, missing_interval.
    """
    rep = CleaningReport(raw_rows=len(raw))
    df = raw.copy()

    known = set(customers["customer_id"])
    invalid = ~df["customer_id"].isin(known)
    rep.invalid_customer_rows = int(invalid.sum())
    quarantined = [df[invalid].assign(reason="unknown_customer")]
    df = df[~invalid]

    # Negative or non-numeric meter values are physically invalid.
    neg = df["meter_reading_kl"] < 0
    quarantined.append(df[neg].assign(reason="negative_reading"))
    df = df[~neg]

    before = len(df)
    df = df.drop_duplicates()
    rep.exact_duplicates_removed = before - len(df)

    # Same customer+timestamp with different values: quarantine all copies.
    key = ["customer_id", "timestamp_ist"]
    conflict = df.duplicated(key, keep=False)
    rep.conflicting_quarantined = int(conflict.sum())
    quarantined.append(df[conflict].assign(reason="conflicting_reading"))
    df = df[~conflict]

    rep.missing_readings = int(df["meter_reading_kl"].isna().sum())
    df = df.sort_values(key).reset_index(drop=True)

    # Usage = reading - previous reading, only across exactly one hour.
    g = df.groupby("customer_id", sort=False)
    prev_reading = g["meter_reading_kl"].shift(1)
    prev_ts = g["timestamp_ist"].shift(1)
    gap = df["timestamp_ist"] - prev_ts
    df["usage_kl"] = df["meter_reading_kl"] - prev_reading
    df["missing_interval"] = prev_ts.notna() & (gap != pd.Timedelta(hours=1))
    df["negative_usage"] = df["usage_kl"] < -config.USAGE_TOLERANCE_KL
    df["usage_valid"] = df["usage_kl"].notna() & ~df["missing_interval"] & ~df["negative_usage"]
    df.loc[~df["usage_valid"], "usage_kl"] = np.nan

    rep.negative_usage_flags = int(df["negative_usage"].sum())
    rep.missing_interval_flags = int(df["missing_interval"].sum())
    rep.clean_rows = len(df)
    rep.quarantine = pd.concat(quarantined, ignore_index=True)
    return df, rep


def daily_usage(clean: pd.DataFrame) -> pd.DataFrame:
    """Step 5: aggregate to days. A day is *complete* when all 24 hourly
    usages are valid. Incomplete days fall back to the day-boundary difference
    (closing 23:00 reading minus previous day's 23:00 reading), which is still
    a valid total even when hourly values are missing.
    """
    df = clean.copy()
    df["date"] = df["timestamp_ist"].dt.normalize()
    agg = df.groupby(["customer_id", "date"]).agg(
        hourly_sum=("usage_kl", "sum"),
        valid_hours=("usage_valid", "sum"),
    ).reset_index()

    eod = df[df["timestamp_ist"].dt.hour == 23][["customer_id", "date", "meter_reading_kl"]]
    eod = eod.rename(columns={"meter_reading_kl": "eod_reading"})
    agg = agg.merge(eod, on=["customer_id", "date"], how="left").sort_values(["customer_id", "date"])
    agg["boundary_usage"] = agg["eod_reading"] - agg.groupby("customer_id")["eod_reading"].shift(1)

    agg["is_complete"] = agg["valid_hours"] == 24
    agg["usage_kl"] = np.where(agg["is_complete"], agg["hourly_sum"], agg["boundary_usage"])
    return agg[["customer_id", "date", "usage_kl", "is_complete", "valid_hours", "eod_reading"]].reset_index(drop=True)


def month_end_readings(clean: pd.DataFrame) -> pd.DataFrame:
    """Trusted billing-cycle boundaries: the last hourly reading of each month
    (YYYY-MM-last-day 23:00). Missing boundary -> NaN (bill needs review)."""
    df = clean.copy()
    df["month"] = df["timestamp_ist"].dt.to_period("M")
    month_end = df["timestamp_ist"].dt.is_month_end & (df["timestamp_ist"].dt.hour == 23)
    b = df[month_end][["customer_id", "month", "meter_reading_kl"]]
    return b.rename(columns={"meter_reading_kl": "boundary_reading_kl"}).reset_index(drop=True)


def load_clean_readings(data_dir=None) -> tuple[pd.DataFrame, CleaningReport]:
    return clean_readings(load_raw_readings(data_dir), load_customers(data_dir))


# --------------------------------------------------------------------------
# Complaint text preprocessing
# --------------------------------------------------------------------------
_EMAIL = re.compile(r"[\w.+-]+@[\w-]+\.[\w.-]+")
_PHONE = re.compile(r"(?<!\w)(?:\+?\d[\d\s-]{8,}\d)(?!\w)")
_ACCOUNT = re.compile(r"\b(?:acc(?:ount)?|a/c)\s*(?:no\.?|number|#)?\s*[:#]?\s*\d{4,}\b", re.I)
_WS = re.compile(r"\s+")


def scrub_pii(text: str) -> str:
    text = _EMAIL.sub(" [email] ", text)
    text = _ACCOUNT.sub(" [account] ", text)
    text = _PHONE.sub(" [phone] ", text)
    return text


def normalize_complaint_text(text: str | float | None) -> str:
    """Remove PII, lower-case and collapse whitespace. Error codes (e.g.
    ERR-504) and negations ("not", "no", "does not") are kept on purpose."""
    if text is None or (isinstance(text, float) and np.isnan(text)):
        return ""
    t = scrub_pii(str(text)).lower()
    t = re.sub(r"[^\w\s\-\[\]?']", " ", t)  # keep hyphenated error codes
    return _WS.sub(" ", t).strip()


def dedupe_complaints(df: pd.DataFrame) -> pd.DataFrame:
    """Deduplicate by ticket ID only - identical text from different customers
    is evidence of a shared incident, not a duplicate."""
    return df.drop_duplicates("complaint_id", keep="first")
