import pandas as pd

from .conftest import ADMIN, BILLING, C001, SUPPORT

OVERCHARGED = {  # B0003 from the supplied drafts (labelled overcharge)
    "bill_id": "B0003", "customer_id": "C001", "billing_month": "2025-04",
    "draft_created_at_ist": "2025-05-01 09:00:00", "opening_reading_kl": 3651.015,
    "closing_reading_kl": 4629.003, "billed_usage_kl": 977.988, "rate_inr_per_kl": 80,
    "fixed_charge_inr": 500, "draft_amount_inr": 98423.80,
}


def test_auth_and_roles(client):
    assert client.get("/risks").status_code == 401
    assert client.get("/risks", headers=C001).status_code == 403
    assert client.post("/bills/validate", json=OVERCHARGED, headers=SUPPORT).status_code == 403
    assert client.get("/forecast/C002", headers=C001).status_code == 403     # other customer's data
    assert client.get("/forecast/C001", headers=C001).status_code == 200


def test_bill_hold_review_correct_notify(client):
    r = client.post("/bills/validate", json=OVERCHARGED, headers=BILLING).json()
    assert r["decision"] == "hold" and r["error_type"] == "overcharge"
    assert r["expected_amount_inr"] == 78739.04
    case_id = r["case_id"]

    queue = client.get("/risks", headers=ADMIN).json()
    assert queue[0]["case_id"] == case_id and queue[0]["severity"] == "high"

    # Dismiss needs a reason; consumption-style actions can't correct a bill.
    assert client.patch(f"/risks/{case_id}", json={"action": "dismiss"}, headers=BILLING).status_code == 400
    c = client.patch(f"/risks/{case_id}", headers=BILLING, json={
        "action": "correct", "reason": "Recomputed from trusted readings", "notify_customer": True}).json()
    assert c["status"] == "resolved" and c["bill"]["status"] == "corrected"
    assert c["bill"]["payload"]["draft_amount_inr"] == 78739.04
    assert client.patch(f"/risks/{case_id}", json={"action": "confirm"}, headers=BILLING).status_code == 409

    notes = client.get("/notifications", headers=ADMIN).json()
    assert len(notes) == 1 and notes[0]["approved_by"] == "billing:staff"
    actions = [a["action"] for a in client.get("/audit", headers=ADMIN).json()]
    assert "validate_bill" in actions and "risk_correct" in actions


def test_readings_idempotent_conflict_and_alert_merge(client):
    base = {"customer_id": "C002", "timestamp_ist": "2025-11-20 03:00:00", "meter_reading_kl": None}
    # Use the historical 02:00 reading as the previous value; add a large jump.
    from smart_water import api
    hist = api._state["svc"].history
    v2 = float(hist[(hist.customer_id == "C002") & (hist.timestamp_ist == "2025-11-20 02:00")]
               ["meter_reading_kl"].iloc[0])
    base["meter_reading_kl"] = v2 + 6.0
    r1 = client.post("/readings", json=base, headers=ADMIN).json()
    assert r1["status"] == "valid" and r1["usage_kl"] == 6.0
    assert r1["alert_type"] == "spike" and r1["case_id"]

    again = client.post("/readings", json=base, headers=ADMIN).json()
    assert again["duplicate"] is True

    conflict = client.post("/readings", headers=ADMIN, json={**base, "meter_reading_kl": v2 + 1,
                                                              "event_id": "other-id"}).json()
    assert conflict["status"] == "quarantined"

    # The next hour's spike merges into the same open case.
    nxt = {"customer_id": "C002", "timestamp_ist": "2025-11-20 04:00:00", "meter_reading_kl": v2 + 12.0}
    r2 = client.post("/readings", json=nxt, headers=ADMIN).json()
    assert r2["case_id"] == r1["case_id"]
    case = client.get(f"/risks/{r1['case_id']}", headers=ADMIN).json()
    assert case["alert_count"] == 2

    # A consumption case can't "correct" a bill.
    bad = client.patch(f"/risks/{r1['case_id']}", headers=ADMIN, json={"action": "correct", "reason": "x"})
    assert bad.status_code == 400


def test_complaint_burst_creates_incident_and_collective_close(client):
    t0 = pd.Timestamp("2025-06-01 09:00")
    texts = ["Download invoice gives an error", "Unable to download my invoice", "The billing PDF fails to open",
             "The portal will not load my bill", "Download invoice gives an error Please check.",
             "Hi team, Unable to download my invoice"]
    incident = None
    for i, t in enumerate(texts):
        r = client.post("/complaints", headers=ADMIN, json={
            "complaint_id": f"T{i}", "complaint_text": t, "customer_id": f"C00{i + 1}",
            "created_at_ist": str(t0 + pd.Timedelta(minutes=10 * i))}).json()
        assert r["routing"]["team"] == "IT support"
        incident = r["incident_id"] or incident
    assert incident is not None
    other = client.post("/complaints", headers=C001, json={"complaint_id": "T9",
                        "complaint_text": "My invoice total is incorrect",
                        "created_at_ist": str(t0 + pd.Timedelta(minutes=70))}).json()
    assert other["incident_id"] is None and other["routing"]["team"] == "Billing"

    inc = client.get(f"/incidents/{incident}", headers=ADMIN).json()
    assert inc["status"] == "candidate" and inc["ticket_count"] == len(texts)

    # Spam is marked with a reason, not discarded; it stays out of the closure.
    client.patch("/complaints/T5", headers=SUPPORT, json={"status": "duplicate", "reason": "same customer resent"})
    assert client.patch(f"/incidents/{incident}", headers=SUPPORT,
                        json={"action": "close"}).status_code == 409          # must be verified first
    for step in [{"action": "confirm"}, {"action": "start_investigation"},
                 {"action": "mark_fixed", "reason": "PDF renderer restarted"}, {"action": "verify_fix"},
                 {"action": "edit", "exception_tickets": ["T0"], "reason": "customer still reports issue"},
                 {"action": "close", "notify_customers": True}]:
        r = client.patch(f"/incidents/{incident}", headers=SUPPORT, json=step)
        assert r.status_code == 200, r.text
    tickets = {t["complaint_id"]: t["status"] for t in r.json()["tickets"]}
    assert tickets == {"T0": "exception", "T1": "closed", "T2": "closed", "T3": "closed", "T4": "closed",
                       "T5": "duplicate"}
    assert len(client.get("/notifications", headers=ADMIN).json()) == 4


def test_forecast_and_customer_summary(client):
    f = client.get("/forecast/C001", params={"as_of": "2025-12-15"}, headers=ADMIN).json()
    assert len(f["next_days"]) == 7
    assert f["month_estimate"]["disclaimer"].startswith("Estimate only")
    s = client.get("/customers/C001/summary", headers=C001).json()
    assert s["customer_type"] == "Hotel" and len(s["trend"]) == 60
    assert client.get("/model-metrics", headers=ADMIN).status_code in (200, 404)
    assert client.get("/health").json()["status"] == "ok"


def test_customer_portal_bills_and_bill_questions(client):
    ok = {**OVERCHARGED, "bill_id": "B0002", "billing_month": "2025-03", "opening_reading_kl": 2694.278,
          "closing_reading_kl": 3651.015, "billed_usage_kl": 956.737, "draft_amount_inr": 77038.96}
    assert client.post("/bills/validate", json=ok, headers=BILLING).json()["decision"] == "release"
    held = client.post("/bills/validate", json=OVERCHARGED, headers=BILLING).json()
    assert held["decision"] == "hold"
    # A second draft for the same month (duplicate) must not appear to the customer.
    client.post("/bills/validate", json={**OVERCHARGED, "bill_id": "B0003-DUP"}, headers=BILLING)

    bills = client.get("/customers/C001/bills", headers=C001).json()
    assert [b["billing_month"] for b in bills] == ["2025-04", "2025-03"]
    apr, mar = bills
    assert apr["status"] == "being_checked" and apr["amount_inr"] is None      # held drafts show no amount
    assert mar["status"] == "issued" and mar["amount_inr"] == 77038.96
    assert mar["water_charge_inr"] + mar["fixed_charge_inr"] == mar["amount_inr"]
    assert client.get("/customers/C002/bills", headers=C001).status_code == 403

    # Ask about a bill: linked to the bill and routed; other customers' bills are refused.
    r = client.post("/complaints", headers=C001, json={
        "complaint_id": "WQ1", "bill_id": "B0002",
        "complaint_text": "Question about bill B0002: the bill amount looks too high"}).json()
    assert r["routing"]["team"] == "Billing"
    assert client.post("/complaints", headers={"X-API-Key": "customer-c002-key"}, json={
        "complaint_id": "WQ2", "bill_id": "B0002", "complaint_text": "why"}).status_code == 403
    detail = client.get("/customers/C001/bills/B0002", headers=C001).json()
    assert detail["question_count"] == 1 and detail["questions"][0]["complaint_id"] == "WQ1"
    mine = client.get("/customers/C001/complaints", headers=C001).json()
    assert [c["complaint_id"] for c in mine] == ["WQ1"]

    # Staff see the bill with its held case, and the question.
    b = client.get("/bills/B0003", headers=ADMIN).json()
    assert b["status"] == "on_hold" and b["case"]["status"] == "open"
    assert client.get("/bills", headers=ADMIN).json()[0]["amount_inr"] is not None


def test_manual_triage_assignment(client):
    r = client.post("/complaints", headers=ADMIN, json={
        "complaint_id": "MT1", "customer_id": "C003", "complaint_text": "Pipe burst outside, flooding the lobby"}).json()
    assert r["routing"]["needs_manual_triage"]
    assert client.patch("/complaints/MT1", headers=SUPPORT, json={"category": "supply"}).status_code == 422
    c = client.patch("/complaints/MT1", headers=SUPPORT,
                     json={"category": "supply", "reason": "Burst main - field crew"}).json()
    assert c["team"] == "Field operations" and c["needs_manual_triage"] == 0 and c["status"] == "open"
    c = client.patch("/complaints/MT1", headers=SUPPORT, json={"status": "closed", "reason": "Repaired"}).json()
    assert c["status"] == "closed" and [h["event"] for h in c["history"]][-2:] == ["assigned", "status:closed"]
    assert client.get("/complaints/MT1", headers=ADMIN).json()["status"] == "closed"


def test_bill_dry_run_stores_nothing(client):
    r = client.post("/bills/validate?dry_run=true", json=OVERCHARGED, headers=BILLING).json()
    assert r["decision"] == "hold" and r["dry_run"] and r["case_id"] is None
    assert client.get("/bills", headers=ADMIN).json() == [] and client.get("/risks", headers=ADMIN).json() == []
    again = client.post("/bills/validate?dry_run=true", json=OVERCHARGED, headers=BILLING).json()
    assert again["error_type"] == "overcharge"          # not flagged as a duplicate of itself


def test_reassigning_tickets_regroups_and_manual_incident(client):
    # Unclear "bill not received" tickets land in different categories; moving
    # them to one team must re-check grouping (5 similar within 24 h -> incident).
    texts = ["last bill not recieved", "Latest bill not generated", "i didnt recieved last bill",
             "i dont see my last bill", "why i didnt recieve my last bill"]
    ids = []
    for i, t in enumerate(texts):
        client.post("/complaints", headers=ADMIN, json={"complaint_id": f"NB{i}", "customer_id": f"C00{i + 1}",
                    "complaint_text": t, "created_at_ist": f"2025-12-05 14:1{i}:00"})
        ids.append(f"NB{i}")
    for i, cat in zip(ids, ["general", "meter", "supply", "general", "meter"]):   # start spread out
        client.patch(f"/complaints/{i}", headers=BILLING, json={"category": cat, "reason": "first guess"})
    inc = None
    for i in ids:
        c = client.patch(f"/complaints/{i}", headers=BILLING,
                         json={"category": "billing", "reason": "bill not received"}).json()
        inc = c["incident_id"] or inc
    assert inc, "moving the 5th similar ticket to Billing should suggest an incident"
    d = client.get(f"/incidents/{inc}", headers=ADMIN).json()
    assert d["status"] == "candidate" and d["ticket_count"] == 5 and d["category"] == "billing"

    # Manual grouping: staff pick 2 tickets the system did not group.
    for k, t in enumerate(["Meter shows wrong reading", "My meter value seems wrong"]):
        client.post("/complaints", headers=ADMIN, json={"complaint_id": f"MG{k}", "customer_id": "C009",
                    "complaint_text": t, "created_at_ist": f"2025-12-06 09:0{k}:00"})
    assert client.post("/incidents", headers=BILLING, json={"complaint_ids": ["MG0", "MG1"]}).status_code == 403
    assert client.post("/incidents", headers=SUPPORT, json={"complaint_ids": ["MG0", "NB0"]}).status_code == 400
    m = client.post("/incidents", headers=SUPPORT, json={"complaint_ids": ["MG0", "MG1"], "reason": "same meter"}).json()
    assert m["status"] == "candidate" and {t["complaint_id"] for t in m["tickets"]} == {"MG0", "MG1"}
