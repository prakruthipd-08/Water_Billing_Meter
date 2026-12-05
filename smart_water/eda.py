"""Exploratory data analysis (design section 3): descriptive checks and plots.

Counts are descriptive checks, not model results.
"""

from __future__ import annotations

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt  # noqa: E402
import pandas as pd  # noqa: E402

from . import config, data  # noqa: E402


def run_eda(out_dir=None) -> dict:
    out = config.FIGURES_DIR if out_dir is None else out_dir
    out.mkdir(parents=True, exist_ok=True)

    raw = data.load_raw_readings()
    customers = data.load_customers()
    clean, rep = data.clean_readings(raw, customers)
    alabels = data.load_anomaly_labels()
    bills = data.load_bills()
    blabels = data.load_bill_labels()
    comp = data.load_complaints()
    clabels = data.load_complaint_labels()

    summary = {
        "raw_meter_records": int(len(raw)),
        "duplicate_rows": int(raw.duplicated().sum()),
        "missing_readings": int(raw["meter_reading_kl"].isna().sum()),
        "cleaning": rep.as_dict(),
        "hourly_event_labels": alabels["event_label"].value_counts().to_dict(),
        "draft_billing_errors": blabels["billing_event_label"].value_counts().to_dict(),
        "complaint_categories": clabels["category_label"].value_counts().to_dict(),
        "customers_by_type": customers["customer_type"].value_counts().to_dict(),
        "bills": int(len(bills)), "complaints": int(len(comp)),
    }
    inc = comp.merge(clabels, on="complaint_id").dropna(subset=["incident_label"])
    summary["known_incidents"] = {
        k: {"tickets": int(len(g)), "days": sorted(g["created_at_ist"].dt.date.astype(str).unique().tolist())}
        for k, g in inc.groupby("incident_label")
    }

    df = clean.merge(customers[["customer_id", "customer_type"]], on="customer_id")
    df["hour"] = df["timestamp_ist"].dt.hour

    # 1. Hourly usage profile by customer type
    fig, ax = plt.subplots(figsize=(8, 4.5))
    for t, g in df.groupby("customer_type"):
        ax.plot(g.groupby("hour")["usage_kl"].median(), label=t, lw=2)
    ax.set(title="Median hourly usage by customer type", xlabel="Hour of day (IST)", ylabel="kL / hour")
    ax.legend(frameon=False); ax.grid(alpha=.3)
    fig.tight_layout(); fig.savefig(out / "hourly_usage_by_type.png", dpi=120); plt.close(fig)

    # 2. Daily usage trends
    daily = data.daily_usage(clean).merge(customers[["customer_id", "customer_type"]], on="customer_id")
    fig, ax = plt.subplots(figsize=(10, 4.5))
    for t, g in daily.groupby("customer_type"):
        ax.plot(g.groupby("date")["usage_kl"].mean().rolling(7).mean(), label=t, lw=1.6)
    ax.set(title="Daily usage per customer (7-day rolling mean)", ylabel="kL / day")
    ax.legend(frameon=False); ax.grid(alpha=.3)
    fig.tight_layout(); fig.savefig(out / "daily_usage_trend.png", dpi=120); plt.close(fig)

    # 3. Monthly bill differences (draft - independently expected)
    b = bills.merge(blabels, on="bill_id")
    b["diff"] = b["draft_amount_inr"] - b["expected_amount_inr"]
    fig, ax = plt.subplots(figsize=(10, 4.5))
    colors = b["billing_event_label"].map(lambda l: "#9aa5b1" if l == "normal" else "#d64545")
    ax.bar(b["bill_id"], b["diff"], color=colors)
    ax.set(title="Draft minus expected bill amount (red = labelled error)", ylabel="INR", xticks=[])
    ax.grid(alpha=.3, axis="y")
    fig.tight_layout(); fig.savefig(out / "bill_differences.png", dpi=120); plt.close(fig)

    # 4. Complaint volume by category and hour
    c = comp.merge(clabels, on="complaint_id")
    fig, axes = plt.subplots(1, 2, figsize=(11, 4))
    c["category_label"].value_counts().plot.bar(ax=axes[0], color="#3b82c4")
    axes[0].set(title="Complaints by category", xlabel="")
    c.groupby([c["created_at_ist"].dt.hour, "category_label"]).size().unstack(fill_value=0).plot(ax=axes[1])
    axes[1].set(title="Complaints by hour of day", xlabel="Hour")
    axes[1].legend(frameon=False, fontsize=8)
    fig.tight_layout(); fig.savefig(out / "complaints_by_category_hour.png", dpi=120); plt.close(fig)

    # 5. Incident spike
    per_day = c.groupby([c["created_at_ist"].dt.date, "category_label"]).size().unstack(fill_value=0)
    fig, ax = plt.subplots(figsize=(10, 4))
    per_day.plot(ax=ax, lw=1)
    ax.set(title="Daily complaints by category (portal incident on 12 Nov)", xlabel="", ylabel="tickets")
    ax.legend(frameon=False, fontsize=8); ax.grid(alpha=.3)
    fig.tight_layout(); fig.savefig(out / "incident_spike.png", dpi=120); plt.close(fig)

    # 6. Labelled anomalies for one office customer
    one = clean[clean["customer_id"] == "C002"].merge(alabels, on=["customer_id", "timestamp_ist"])
    one = one[(one["timestamp_ist"] >= "2025-01-01") & (one["timestamp_ist"] < "2025-02-15")]
    fig, ax = plt.subplots(figsize=(10, 4))
    ax.plot(one["timestamp_ist"], one["usage_kl"], lw=.6, color="#52606d")
    for lbl, col in [("simulated_leak", "#f0b429"), ("spike", "#d64545")]:
        s = one[one["event_label"] == lbl]
        ax.scatter(s["timestamp_ist"], s["usage_kl"], s=8, color=col, label=lbl, zorder=3)
    ax.set(title="C002 (office) hourly usage with labelled events", ylabel="kL / hour")
    ax.legend(frameon=False)
    fig.tight_layout(); fig.savefig(out / "c002_labelled_events.png", dpi=120); plt.close(fig)

    summary["figures"] = sorted(p.name for p in out.glob("*.png"))
    return summary


if __name__ == "__main__":
    import json
    print(json.dumps(run_eda(), indent=2, default=str))
