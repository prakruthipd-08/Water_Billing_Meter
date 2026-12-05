"""Replay the CSV records by timestamp through the REST API to simulate live
ingestion end-to-end (design build-order step 8). No streaming infra needed.

    python -m smart_water.replay                       # in-process API, default window
    python -m smart_water.replay --start 2025-11-01 --end 2025-12-31
    python -m smart_water.replay --url http://127.0.0.1:8000   # against a running server
    python -m smart_water.replay --demo-workflow       # also walk through reviews/incident closure

Labels are used only *after* the replay, to report how the live pipeline did.
"""

from __future__ import annotations

import argparse
import time

import pandas as pd

from . import config, data

ADMIN = {"X-API-Key": "admin-demo-key"}


def _client(url: str | None):
    if url:
        import httpx
        return httpx.Client(base_url=url, timeout=60)
    from fastapi.testclient import TestClient

    from .api import app
    return TestClient(app)


def build_timeline(start: str, end: str, readings_customers: list[str] | None = None,
                   events_from: str = "2025-01-01") -> pd.DataFrame:
    """Hourly readings in [start, end]; bills and complaints from events_from
    to end (they are few, and replaying the whole year tests grouping for
    false positives)."""
    s, e = pd.Timestamp(start), pd.Timestamp(end) + pd.Timedelta(hours=23)
    ef = min(pd.Timestamp(events_from), s)
    raw = data.load_raw_readings()   # raw on purpose: duplicates + gaps exercise validation
    r = raw[(raw["timestamp_ist"] >= s) & (raw["timestamp_ist"] <= e)]
    if readings_customers:
        r = r[r["customer_id"].isin(readings_customers)]
    ev = [pd.DataFrame({"ts": r["timestamp_ist"], "kind": "reading", "payload": r.to_dict("records")})]
    b = data.load_bills()
    b = b[(b["draft_created_at_ist"] >= ef) & (b["draft_created_at_ist"] <= e)]
    ev.append(pd.DataFrame({"ts": b["draft_created_at_ist"], "kind": "bill", "payload": b.to_dict("records")}))
    c = data.load_complaints()
    c = c[(c["created_at_ist"] >= ef) & (c["created_at_ist"] <= e)]
    ev.append(pd.DataFrame({"ts": c["created_at_ist"], "kind": "complaint", "payload": c.to_dict("records")}))
    order = {"reading": 0, "bill": 1, "complaint": 2}
    tl = pd.concat(ev, ignore_index=True)
    tl["o"] = tl["kind"].map(order)
    return tl.sort_values(["ts", "o"], kind="stable").reset_index(drop=True)


def _post(client, kind: str, p: dict):
    if kind == "reading":
        v = p["meter_reading_kl"]
        body = {"customer_id": p["customer_id"], "timestamp_ist": str(p["timestamp_ist"]),
                "meter_reading_kl": None if pd.isna(v) else float(v),
                "event_id": f"{p['customer_id']}|{p['timestamp_ist']}"}
        return client.post("/readings", json=body, headers=ADMIN)
    if kind == "bill":
        body = {k: (str(v) if k == "draft_created_at_ist" else v) for k, v in p.items()}
        return client.post("/bills/validate", json=body, headers=ADMIN)
    body = {"complaint_id": p["complaint_id"], "complaint_text": p["complaint_text"],
            "customer_id": p["customer_id"], "created_at_ist": str(p["created_at_ist"]),
            "bill_id": None if pd.isna(p["bill_id"]) else p["bill_id"]}
    return client.post("/complaints", json=body, headers=ADMIN)


def replay(start: str, end: str, url: str | None = None, reset: bool = True,
           customers: list[str] | None = None, demo_workflow: bool = False, quiet: bool = False,
           events_from: str = "2025-01-01") -> dict:
    client = _client(url)
    with client:
        if reset and not url:
            from .api import get_service
            get_service().db.reset()
        tl = build_timeline(start, end, customers, events_from)
        counts = tl["kind"].value_counts().to_dict()
        if not quiet:
            print(f"Replaying {len(tl):,} events {start} .. {end}: {counts}")
        t0, errors = time.time(), []
        for i, row in enumerate(tl.itertuples()):
            resp = _post(client, row.kind, row.payload)
            if resp.status_code >= 400:
                errors.append((row.kind, resp.status_code, resp.text[:200]))
            if not quiet and (i + 1) % 2000 == 0:
                print(f"  {i + 1:,}/{len(tl):,} events ({time.time() - t0:.0f}s)")
        dash = client.get("/dashboard", headers=ADMIN).json()
        report = {"events": counts, "errors": errors[:10], "error_count": len(errors),
                  "seconds": round(time.time() - t0, 1), "dashboard": dash,
                  "evaluation": evaluate_replay(client, start, end, customers)}
        if demo_workflow:
            report["workflow"] = run_demo_workflow(client)
    if not quiet:
        _print_report(report)
    return report


def evaluate_replay(client, start, end, customers) -> dict:
    """Compare what the live pipeline produced with the held-out label files."""
    risks = client.get("/risks", params={"limit": 1000}, headers=ADMIN).json()
    bills = client.get("/bills", headers=ADMIN).json()
    incidents = client.get("/incidents", headers=ADMIN).json()
    out = {}

    # Consumption cases vs labelled events in the window
    lab = data.load_anomaly_labels()
    s, e = pd.Timestamp(start), pd.Timestamp(end) + pd.Timedelta(hours=23)
    lab = lab[(lab["timestamp_ist"] >= s) & (lab["timestamp_ist"] <= e) & (lab["event_label"] != "normal")]
    if customers:
        lab = lab[lab["customer_id"].isin(customers)]
    lab = lab.sort_values(["customer_id", "timestamp_ist"])
    new = (lab["customer_id"] != lab["customer_id"].shift()) | (lab["timestamp_ist"].diff() > pd.Timedelta(hours=1))
    lab["ep"] = new.cumsum()
    episodes = lab.groupby("ep").agg(customer_id=("customer_id", "first"), start=("timestamp_ist", "min"),
                                     end=("timestamp_ist", "max"), label=("event_label", "first"))
    cons = [r for r in risks if r["case_type"] == "consumption" and r["bill_id"] is None]
    pad = pd.Timedelta(hours=config.ALERT_MERGE_GAP_HOURS)

    def overlaps(case, ep):
        return case["customer_id"] == ep.customer_id and \
            pd.Timestamp(case["first_event_at"]) <= ep.end + pad and pd.Timestamp(case["last_event_at"]) >= ep.start

    detected = sum(any(overlaps(c, ep) for c in cons) for ep in episodes.itertuples())
    true_cases = sum(any(overlaps(c, ep) for ep in episodes.itertuples()) for c in cons)
    out["consumption"] = {"labelled_episodes": int(len(episodes)), "episodes_with_case": int(detected),
                          "cases": len(cons), "cases_matching_label": int(true_cases)}

    # Draft bills vs labels
    bl = data.load_bill_labels().set_index("bill_id")["billing_event_label"]
    held = {b["bill_id"] for b in bills if b["decision"] == "hold"}
    errs = {b["bill_id"] for b in bills if bl.get(b["bill_id"], "normal") != "normal"}
    out["billing"] = {"drafts": len(bills), "labelled_errors": len(errs), "held": len(held),
                      "errors_held": len(held & errs), "false_holds": len(held - errs)}

    # Incidents vs labelled incident
    cl = data.load_complaint_labels().set_index("complaint_id")["incident_label"]
    inc_out = []
    for i in incidents:
        tickets = client.get("/complaints", params={"incident_id": i["incident_id"]}, headers=ADMIN).json()
        labels = pd.Series([cl.get(t["complaint_id"]) for t in tickets]).value_counts(dropna=False).to_dict()
        inc_out.append({"incident_id": i["incident_id"], "status": i["status"], "tickets": len(tickets),
                        "label_breakdown": {str(k): int(v) for k, v in labels.items()}})
    out["incidents"] = inc_out
    return out


def run_demo_workflow(client) -> dict:
    """Walk through the human-in-the-loop steps with the demo roles."""
    billing_key = {"X-API-Key": "billing-demo-key"}
    support_key = {"X-API-Key": "support-demo-key"}
    log = []
    bc = client.get("/risks", params={"case_type": "billing", "status": "open"}, headers=ADMIN).json()
    if bc:
        r = client.patch(f"/risks/{bc[0]['case_id']}", headers=billing_key, json={
            "action": "correct", "reason": "Recomputed from trusted meter boundaries and tariff",
            "notify_customer": True}).json()
        log.append(f"billing case {r['case_id']} -> {r['status']} (bill {r['bill_id']} {r['bill']['status']})")
    cc = client.get("/risks", params={"case_type": "consumption", "status": "open"}, headers=ADMIN).json()
    if cc:
        r = client.patch(f"/risks/{cc[0]['case_id']}", headers=ADMIN,
                         json={"action": "request_inspection", "notify_customer": True}).json()
        log.append(f"consumption case {r['case_id']} -> {r['status']}")
    if len(cc) > 1:
        r = client.patch(f"/risks/{cc[-1]['case_id']}", headers=ADMIN,
                         json={"action": "dismiss", "reason": "Planned event at premises (verified by phone)"}).json()
        log.append(f"consumption case {r['case_id']} -> {r['status']}")
    incs = client.get("/incidents", params={"status": "candidate"}, headers=ADMIN).json()
    if incs:
        iid = incs[0]["incident_id"]
        steps = [{"action": "confirm", "team": "IT support"}, {"action": "start_investigation"},
                 {"action": "mark_fixed", "reason": "Invoice PDF service restarted; storage quota raised"},
                 {"action": "verify_fix"}, {"action": "close", "notify_customers": True}]
        for s in steps:
            r = client.patch(f"/incidents/{iid}", headers=support_key, json=s)
            r.raise_for_status()
        inc = r.json()
        log.append(f"incident {iid} -> {inc['status']}; {sum(t['status'] == 'closed' for t in inc['tickets'])} "
                   f"tickets closed together")
    notes = client.get("/notifications", headers=ADMIN).json()
    log.append(f"{len(notes)} approved notifications queued")
    return {"steps": log}


def _print_report(r: dict) -> None:
    d, ev = r["dashboard"], r["evaluation"]
    print(f"\nReplay finished in {r['seconds']}s with {r['error_count']} API errors")
    print(f"  readings ingested {d['readings_ingested']:,}, quarantined {d['quarantined_readings']}")
    print(f"  open risk cases {d['open_risk_cases']} (billing {d['open_billing_cases']}, "
          f"consumption {d['open_consumption_cases']})")
    print(f"  drafts validated {d['drafts_validated']}, on hold {d['drafts_on_hold']}")
    print(f"  complaints {d['complaints']}, manual triage {d['manual_triage']}, open incidents {d['open_incidents']}")
    print("Against held-out labels:")
    print(f"  consumption: {ev['consumption']}")
    print(f"  billing:     {ev['billing']}")
    for i in ev["incidents"]:
        print(f"  incident:    {i}")
    if "workflow" in r:
        print("Workflow demo:")
        for s in r["workflow"]["steps"]:
            print(f"  - {s}")


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--start", default="2025-11-01", help="first day of hourly readings to replay")
    ap.add_argument("--end", default="2025-11-21", help="last day replayed (all event types)")
    ap.add_argument("--events-from", default="2025-01-01", help="first day of bills/complaints to replay")
    ap.add_argument("--url", default=None, help="replay against a running server instead of in-process")
    ap.add_argument("--customers", default=None, help="comma-separated customer ids for readings")
    ap.add_argument("--no-reset", action="store_true", help="keep existing database contents")
    ap.add_argument("--demo-workflow", action="store_true")
    a = ap.parse_args()
    replay(a.start, a.end, a.url, not a.no_reset, a.customers.split(",") if a.customers else None,
           a.demo_workflow, events_from=a.events_from)


if __name__ == "__main__":
    main()
