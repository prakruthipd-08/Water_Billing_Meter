"""Application services: the review workflow that sits behind the API.

New event -> validate -> score/check -> create or update risk case ->
admin reviews evidence -> confirm / correct / dismiss with reason ->
approved notification -> audit log.          (design section 4, review workflow)
"""

from __future__ import annotations

import re
from datetime import datetime

import joblib
import numpy as np
import pandas as pd

from . import billing, config, data
from .db import Database, now


class WorkflowError(ValueError):
    """Invalid request or state transition (maps to HTTP 400/404/409)."""

    def __init__(self, msg: str, status: int = 400):
        super().__init__(msg)
        self.status = status


def _ts(x) -> str:
    return pd.Timestamp(x).strftime("%Y-%m-%d %H:%M:%S")


class SmartWaterService:
    def __init__(self, db: Database, models_dir=None, data_dir=None):
        self.db = db
        models_dir = models_dir or config.MODELS_DIR
        try:
            self.detector = joblib.load(models_dir / "consumption_detector.joblib")
            self.complaint_model = joblib.load(models_dir / "complaint_model.joblib")
            self.forecaster = joblib.load(models_dir / "forecaster.joblib")
        except FileNotFoundError as e:
            raise RuntimeError("Model artifacts missing - run `python -m smart_water.train` first") from e

        # Reference data: meter system of record (historical) + trusted tariffs.
        self.customers = data.load_customers(data_dir)
        self.tariffs = billing.TariffEngine.from_customers(self.customers)
        self.history, _ = data.load_clean_readings(data_dir)
        self.daily = data.daily_usage(self.history)
        self.boundaries = billing.boundaries_dict(data.month_end_readings(self.history))

    # ======================================================================
    # Readings -> consumption risk
    # ======================================================================
    def _recent_usage(self, customer_id: str, before: pd.Timestamp, hours: int = 40) -> pd.DataFrame:
        """Recent history: ingested readings take precedence over the
        historical meter system of record."""
        start = before - pd.Timedelta(hours=hours)
        h = self.history[(self.history["customer_id"] == customer_id)
                         & (self.history["timestamp_ist"] >= start) & (self.history["timestamp_ist"] < before)]
        h = h[["customer_id", "timestamp_ist", "meter_reading_kl", "usage_kl"]]
        rows = self.db.query("SELECT customer_id, timestamp_ist, meter_reading_kl, usage_kl FROM readings "
                             "WHERE customer_id=? AND timestamp_ist>=? AND timestamp_ist<? ",
                             (customer_id, _ts(start), _ts(before)))
        if rows:
            d = pd.DataFrame(rows)
            d["timestamp_ist"] = pd.to_datetime(d["timestamp_ist"])
            h = pd.concat([h[~h["timestamp_ist"].isin(d["timestamp_ist"])], d])
        return h.sort_values("timestamp_ist").reset_index(drop=True)

    def ingest_reading(self, customer_id: str, timestamp_ist, meter_reading_kl, event_id: str | None = None,
                       actor: str = "system", score: bool = True) -> dict:
        if customer_id not in set(self.customers["customer_id"]):
            raise WorkflowError(f"Unknown customer_id {customer_id}")
        ts = pd.Timestamp(timestamp_ist)
        if ts.minute or ts.second:
            raise WorkflowError("Readings must be on the hour (hourly meter data)")
        event_id = event_id or f"{customer_id}|{_ts(ts)}"

        # Idempotent replay: the same event id returns the stored result.
        prev = self.db.one("SELECT * FROM readings WHERE event_id=?", (event_id,))
        if prev:
            return {**prev, "duplicate": True}

        val = None if meter_reading_kl is None or (isinstance(meter_reading_kl, float) and np.isnan(meter_reading_kl)) \
            else float(meter_reading_kl)
        if val is not None and val < 0:
            raise WorkflowError("Cumulative meter reading cannot be negative")
        clash = self.db.one("SELECT * FROM readings WHERE customer_id=? AND timestamp_ist=?", (customer_id, _ts(ts)))
        if clash:
            same = clash["meter_reading_kl"] == val
            if same:
                return {**clash, "duplicate": True}
            self.db.insert("quarantine", {"event_id": event_id, "customer_id": customer_id, "timestamp_ist": _ts(ts),
                                          "meter_reading_kl": val, "reason": "conflicting_reading",
                                          "received_at": now()})
            self.db.audit(actor, "quarantine_reading", "reading", event_id, {"existing": clash["meter_reading_kl"]})
            return {"event_id": event_id, "status": "quarantined", "reason": "conflicting_reading"}

        recent = self._recent_usage(customer_id, ts)
        prev_row = recent.iloc[-1] if len(recent) else None
        usage, status = None, "valid"
        if val is None:
            status = "missing_value"
        elif prev_row is None or prev_row["timestamp_ist"] != ts - pd.Timedelta(hours=1) \
                or pd.isna(prev_row["meter_reading_kl"]):
            status = "missing_interval"
        else:
            usage = round(val - float(prev_row["meter_reading_kl"]), 3)
            if usage < -config.USAGE_TOLERANCE_KL:
                status, usage = "negative_usage", None

        result = {"event_id": event_id, "customer_id": customer_id, "timestamp_ist": _ts(ts),
                  "meter_reading_kl": val, "usage_kl": usage, "status": status, "risk_score": None,
                  "alert_type": None, "case_id": None, "ingested_at": now()}
        scored = None
        if score and usage is not None:
            hist = pd.concat([recent[["customer_id", "timestamp_ist", "usage_kl"]],
                              pd.DataFrame([{"customer_id": customer_id, "timestamp_ist": ts, "usage_kl": usage}])])
            scored = self.detector.score_latest(hist)
            if scored:
                result["risk_score"] = round(scored["risk_score"], 4)
                result["alert_type"] = scored["alert_type"] if scored["is_alert"] else None
                if scored["is_alert"]:
                    result["case_id"] = self._upsert_consumption_case(customer_id, ts, scored)
        self.db.insert("readings", result)
        return {**result, "duplicate": False, "scoring": scored}

    def _upsert_consumption_case(self, customer_id: str, ts: pd.Timestamp, s: dict) -> int:
        """Merge consecutive meter alerts into one open case."""
        gap = _ts(ts - pd.Timedelta(hours=config.ALERT_MERGE_GAP_HOURS))
        case = self.db.one("SELECT * FROM risk_cases WHERE case_type='consumption' AND customer_id=? "
                           "AND status IN ('open','confirmed','inspection_requested') AND last_event_at>=? "
                           "ORDER BY case_id DESC LIMIT 1", (customer_id, gap))
        severity = "high" if s["risk_score"] >= 0.8 or s["alert_type"] == "spike" else "medium"
        action = ("Check for a leak / request meter inspection; contact customer if confirmed"
                  if s["alert_type"] == "sustained_elevated_usage"
                  else "Verify the reading and usage with the customer; do not change any bill automatically")
        if case:
            reasons = list(dict.fromkeys(case["reasons"] + s["reasons"]))[:10]
            sev = "high" if "high" in (case["severity"], severity) else "medium"
            self.db.update("risk_cases", "case_id", case["case_id"], {
                "alert_count": case["alert_count"] + 1, "last_event_at": _ts(ts), "severity": sev,
                "risk_score": max(case["risk_score"] or 0, s["risk_score"]), "reasons": reasons,
                "evidence": {**case["evidence"], "latest": {**s["evidence"], "usage_kl": s["usage_kl"],
                                                            "timestamp_ist": _ts(ts)}},
                "updated_at": now()})
            return case["case_id"]
        cid = self.db.insert("risk_cases", {
            "case_type": "consumption", "customer_id": customer_id, "bill_id": None, "severity": severity,
            "status": "open", "risk_score": s["risk_score"], "alert_type": s["alert_type"],
            "first_event_at": _ts(ts), "last_event_at": _ts(ts), "alert_count": 1,
            "recommended_action": action, "reasons": s["reasons"],
            "evidence": {"first": {**s["evidence"], "usage_kl": s["usage_kl"], "timestamp_ist": _ts(ts)},
                         "latest": {**s["evidence"], "usage_kl": s["usage_kl"], "timestamp_ist": _ts(ts)},
                         "customer_type": self._ctype(customer_id)},
            "model_version": s["model_version"], "created_at": now(), "updated_at": now()})
        self.db.audit("system", "create_risk_case", "risk_case", cid, {"type": "consumption", "customer": customer_id})
        return cid

    def _ctype(self, cid):
        r = self.customers[self.customers["customer_id"] == cid]
        return r["customer_type"].iloc[0] if len(r) else None

    # ======================================================================
    # Draft bills -> billing risk
    # ======================================================================
    def _boundary(self, customer_id: str, month: str) -> float | None:
        per = pd.Period(month, "M")
        ts = _ts(per.end_time.normalize() + pd.Timedelta(hours=23))
        r = self.db.one("SELECT meter_reading_kl FROM readings WHERE customer_id=? AND timestamp_ist=?",
                        (customer_id, ts))
        if r and r["meter_reading_kl"] is not None:
            return r["meter_reading_kl"]
        return self.boundaries.get((customer_id, month))

    def validate_bill(self, bill: dict, actor: str = "system", dry_run: bool = False) -> dict:
        """Validate a draft. dry_run=True only reports the outcome: nothing is
        stored, no case is opened (used by the staff "test a draft" tool)."""
        cid, month = bill["customer_id"], str(bill["billing_month"])
        prev_month = str(pd.Period(month, "M") - 1)
        bounds = {(cid, m): v for m in (prev_month, month) if (v := self._boundary(cid, m)) is not None}
        existing = [{"bill_id": b["bill_id"], "customer_id": b["customer_id"], "billing_month": b["billing_month"]}
                    for b in self.db.query("SELECT bill_id, customer_id, billing_month FROM bills WHERE customer_id=?",
                                           (cid,))]
        # Usage history from trusted boundaries before this cycle (last 12 months).
        hist = billing.usage_history(self._boundary, cid, month)

        res = billing.validate_bill(bill, self.tariffs, bounds, existing, hist)
        out = res.to_dict()
        if dry_run:
            return {**out, "case_id": None, "dry_run": True,
                    "bill_status": "would_hold" if res.decision == "hold" else "would_release"}

        prior = self.db.one("SELECT * FROM bills WHERE bill_id=?", (bill["bill_id"],))
        if prior:  # re-validation of a corrected draft
            self.db.update("bills", "bill_id", bill["bill_id"], {"payload": bill, "decision": res.decision,
                           "error_type": res.error_type, "validation": out, "updated_at": now(),
                           "status": "on_hold" if res.decision == "hold" else "released"})
        else:
            self.db.insert("bills", {"bill_id": bill["bill_id"], "customer_id": cid, "billing_month": month,
                                     "payload": bill, "decision": res.decision, "error_type": res.error_type,
                                     "status": "on_hold" if res.decision == "hold" else "released",
                                     "validation": out, "case_id": None, "created_at": now(), "updated_at": now()})
        case_id = None
        if res.risk_type:
            billing_case = res.risk_type == "billing_mismatch"
            case_id = self.db.insert("risk_cases", {
                "case_type": "billing" if billing_case else "consumption", "customer_id": cid,
                "bill_id": bill["bill_id"], "severity": "high" if billing_case else "medium", "status": "open",
                "risk_score": 1.0 if billing_case else 0.6, "alert_type": res.error_type if billing_case
                else "unusual_bill_usage",
                "first_event_at": _ts(bill.get("draft_created_at_ist") or datetime.now()),
                "last_event_at": _ts(bill.get("draft_created_at_ist") or datetime.now()), "alert_count": 1,
                "recommended_action": ("Hold draft and route to Billing; correct to the expected amount"
                                       if billing_case else
                                       "Investigate meter and usage; notify customer or request inspection - "
                                       "do not automatically change the bill"),
                "reasons": res.reasons,
                "evidence": {"checks": out["checks"], "expected_usage_kl": res.expected_usage_kl,
                             "expected_amount_inr": res.expected_amount_inr,
                             "draft_amount_inr": res.draft_amount_inr,
                             "difference_inr": res.amount_difference_inr, "usage_history_kl": [round(h, 3) for h in hist]},
                "model_version": res.model_version, "created_at": now(), "updated_at": now()})
            self.db.update("bills", "bill_id", bill["bill_id"], {"case_id": case_id})
        self.db.audit(actor, "validate_bill", "bill", bill["bill_id"],
                      {"decision": res.decision, "error_type": res.error_type, "case_id": case_id})
        return {**out, "case_id": case_id,
                "bill_status": "on_hold" if res.decision == "hold" else "released"}

    # ======================================================================
    # Risk review
    # ======================================================================
    def list_risks(self, status: str | None = None, case_type: str | None = None,
                   customer_id: str | None = None, limit: int = 200) -> list[dict]:
        sql, args = "SELECT * FROM risk_cases WHERE 1=1", []
        for col, val in (("status", status), ("case_type", case_type), ("customer_id", customer_id)):
            if val:
                sql += f" AND {col}=?"
                args.append(val)
        sql += " ORDER BY CASE severity WHEN 'high' THEN 0 WHEN 'medium' THEN 1 ELSE 2 END, case_id DESC LIMIT ?"
        return self.db.query(sql, (*args, limit))

    def get_risk(self, case_id: int) -> dict:
        r = self.db.one("SELECT * FROM risk_cases WHERE case_id=?", (case_id,))
        if not r:
            raise WorkflowError(f"Risk case {case_id} not found", 404)
        r["audit"] = self.db.query("SELECT * FROM audit_log WHERE entity_type='risk_case' AND entity_id=? "
                                   "ORDER BY id", (str(case_id),))
        if r["bill_id"]:
            r["bill"] = self.db.one("SELECT * FROM bills WHERE bill_id=?", (r["bill_id"],))
        return r

    RISK_ACTIONS = {
        # action: (allowed from statuses, new status, reason required)
        "confirm": ({"open"}, "confirmed", False),
        "request_inspection": ({"open", "confirmed"}, "inspection_requested", False),
        "correct": ({"open", "confirmed"}, "resolved", True),
        "resolve": ({"open", "confirmed", "inspection_requested"}, "resolved", True),
        "dismiss": ({"open", "confirmed", "inspection_requested"}, "dismissed", True),
    }

    def review_risk(self, case_id: int, action: str, actor: str, reason: str | None = None,
                    corrected_amount_inr: float | None = None, notify_customer: bool = False,
                    message: str | None = None) -> dict:
        case = self.get_risk(case_id)
        if action not in self.RISK_ACTIONS:
            raise WorkflowError(f"Unknown action '{action}'. Use one of {sorted(self.RISK_ACTIONS)}")
        allowed, new_status, need_reason = self.RISK_ACTIONS[action]
        if case["status"] not in allowed:
            raise WorkflowError(f"Cannot '{action}' a case in status '{case['status']}'", 409)
        if need_reason and not (reason and reason.strip()):
            raise WorkflowError(f"A reason is required to '{action}'")
        if action == "correct" and case["case_type"] != "billing":
            raise WorkflowError("Only billing cases can be corrected; consumption risk never changes a bill "
                                "automatically - use request_inspection / resolve")

        details = {"action": action, "reason": reason, "from": case["status"], "to": new_status}
        if case["bill_id"]:
            if action == "correct":
                amt = corrected_amount_inr if corrected_amount_inr is not None \
                    else case["evidence"].get("expected_amount_inr")
                if amt is None:
                    raise WorkflowError("corrected_amount_inr required (no expected amount available)")
                bill = self.db.one("SELECT * FROM bills WHERE bill_id=?", (case["bill_id"],))
                payload = {**bill["payload"], "draft_amount_inr": float(amt),
                           "billed_usage_kl": case["evidence"].get("expected_usage_kl",
                                                                  bill["payload"].get("billed_usage_kl"))}
                # Use the trusted cycle boundaries so the issued bill's breakdown adds up.
                month = bill["billing_month"]
                opening = self._boundary(bill["customer_id"], str(pd.Period(month, "M") - 1))
                closing = self._boundary(bill["customer_id"], month)
                if opening is not None and closing is not None:
                    payload.update({"opening_reading_kl": opening, "closing_reading_kl": closing})
                self.db.update("bills", "bill_id", case["bill_id"], {"payload": payload, "status": "corrected",
                                                                     "updated_at": now()})
                details["corrected_amount_inr"] = float(amt)
            elif action == "dismiss" and case["case_type"] == "billing":
                # Reviewer judged the draft correct: release it.
                self.db.update("bills", "bill_id", case["bill_id"], {"status": "released", "updated_at": now()})
            # confirm / inspection keep a billing draft on hold (unresolved high risk stays held)

        self.db.update("risk_cases", "case_id", case_id, {
            "status": new_status, "disposition": action, "disposition_reason": reason,
            "reviewed_by": actor, "updated_at": now()})
        if notify_customer:
            details["notification_id"] = self._queue_notification(
                case["customer_id"], message or self._default_risk_message(case, action),
                "risk_case", case_id, actor)
        self.db.audit(actor, f"risk_{action}", "risk_case", case_id, details)
        return self.get_risk(case_id)

    @staticmethod
    def _default_risk_message(case, action) -> str:
        if case["case_type"] == "billing":
            return (f"Your draft bill {case['bill_id']} was reviewed and corrected before issue."
                    if action == "correct" else f"Your bill {case['bill_id']} has been reviewed.")
        return ("We noticed unusually high water usage at your premises and recommend checking for leaks. "
                "Our team can arrange a meter inspection.")

    def _queue_notification(self, customer_id, message, rtype, rid, approved_by) -> int:
        """Notifications are only queued after an authorised approval."""
        return self.db.insert("notifications", {"customer_id": customer_id, "channel": "portal",
                                                "message": message, "related_type": rtype,
                                                "related_id": str(rid), "approved_by": approved_by,
                                                "status": "queued", "created_at": now()})

    # ======================================================================
    # Complaints -> routing -> incidents
    # ======================================================================
    def submit_complaint(self, complaint_id: str, text: str, created_at_ist=None, customer_id: str | None = None,
                         bill_id: str | None = None, actor: str = "system") -> dict:
        existing = self.db.one("SELECT * FROM complaints WHERE complaint_id=?", (complaint_id,))
        if existing:  # dedupe by ticket id only
            return {**existing, "duplicate": True}
        if not text or not str(text).strip():
            raise WorkflowError("complaint text is required")
        ts = pd.Timestamp(created_at_ist) if created_at_ist else pd.Timestamp.now().floor("s")
        routing = self.complaint_model.route(text)
        redacted = data.scrub_pii(str(text)).strip()

        # Step 2: candidate incident from recent similar tickets in the same category.
        m = self.complaint_model
        window_start = _ts(ts - pd.Timedelta(hours=m.window_hours))
        recent = self.db.query("SELECT complaint_id, text_redacted, incident_id FROM complaints "
                               "WHERE category=? AND created_at_ist>=? AND created_at_ist<=? "
                               "AND status NOT IN ('spam','duplicate','irrelevant') ORDER BY created_at_ist",
                               (routing.category, window_start, _ts(ts)))
        open_inc = {i["incident_id"] for i in self.db.query(
            "SELECT incident_id FROM incidents WHERE status NOT IN ('closed','rejected')")}
        incident_id, linked_now = None, []
        if recent:
            sims = m.similarity([redacted], [r["text_redacted"] for r in recent])[0].tolist()
            groups = [r["incident_id"] if r["incident_id"] in open_inc else None for r in recent]
            action, nbrs = m.decide_group(sims, groups)
            if action.startswith("join:"):
                incident_id = action[5:]
            elif action == "new":
                incident_id = self._create_incident(routing.category, routing.team, ts, redacted)
                linked_now = [recent[k]["complaint_id"] for k in nbrs if not groups[k]]
                for cid in linked_now:
                    self._link(cid, incident_id, actor="system")

        hist = [{"at": now(), "event": "received", "by": actor},
                {"at": now(), "event": "routed", "team": routing.team, "category": routing.category,
                 "confidence": routing.confidence, "manual_triage": routing.needs_manual_triage}]
        if incident_id:
            hist.append({"at": now(), "event": "linked_to_incident", "incident_id": incident_id})
        self.db.insert("complaints", {
            "complaint_id": complaint_id, "customer_id": customer_id, "created_at_ist": _ts(ts),
            "bill_id": bill_id or None, "text_redacted": redacted, "category": routing.category,
            "confidence": routing.confidence, "team": routing.team, "urgent": int(routing.urgent),
            "needs_manual_triage": int(routing.needs_manual_triage), "incident_id": incident_id,
            "status": "open", "status_reason": None, "routing": routing.__dict__, "history": hist,
            "ingested_at": now()})
        if incident_id:
            self.db.update("incidents", "incident_id", incident_id, {"last_ticket_at": _ts(ts), "updated_at": now()})
        self.db.audit(actor, "submit_complaint", "complaint", complaint_id,
                      {"category": routing.category, "team": routing.team, "incident_id": incident_id})
        return {"complaint_id": complaint_id, "routing": routing.__dict__, "incident_id": incident_id,
                "linked_existing_tickets": linked_now, "duplicate": False}

    def _create_incident(self, category, team, ts, sample_text) -> str:
        n = (self.db.one("SELECT COUNT(*) AS n FROM incidents")["n"] or 0) + 1
        iid = f"INC-{pd.Timestamp(ts):%Y%m%d}-{n:03d}"
        self.db.insert("incidents", {"incident_id": iid, "category": category, "team": team, "status": "candidate",
                                     "title": f"Candidate {category} incident: \"{core_phrase(sample_text)[:60]}\"",
                                     "resolution_note": None, "created_at": now(), "updated_at": now(),
                                     "first_ticket_at": _ts(ts), "last_ticket_at": _ts(ts)})
        self.db.audit("system", "suggest_incident", "incident", iid, {"category": category})
        return iid

    def _link(self, complaint_id, incident_id, actor):
        c = self.db.one("SELECT * FROM complaints WHERE complaint_id=?", (complaint_id,))
        if not c:
            raise WorkflowError(f"Complaint {complaint_id} not found", 404)
        hist = c["history"] + [{"at": now(), "event": "linked_to_incident" if incident_id else "unlinked",
                                "incident_id": incident_id or c["incident_id"], "by": actor}]
        self.db.update("complaints", "complaint_id", complaint_id, {"incident_id": incident_id, "history": hist})

    def update_complaint(self, complaint_id: str, status: str | None, reason: str, actor: str,
                         category: str | None = None) -> dict:
        """Review a ticket: assign it to a team (manual triage) and/or change its
        status. Spam / duplicate / irrelevant tickets are marked with a reason,
        never silently discarded."""
        if status is None and category is None:
            raise WorkflowError("Give a new status, a category to assign, or both")
        if status is not None and status not in {"spam", "duplicate", "irrelevant", "open", "closed"}:
            raise WorkflowError("status must be spam, duplicate, irrelevant, open or closed")
        if category is not None and category not in config.CATEGORY_TO_TEAM:
            raise WorkflowError(f"category must be one of {sorted(config.CATEGORY_TO_TEAM)}")
        if not reason or not reason.strip():
            raise WorkflowError("A reason is required")
        c = self.get_complaint(complaint_id)
        changes: dict = {}
        hist = list(c["history"])
        regroup = category is not None and category != c["category"]
        if category is not None:
            team = config.CATEGORY_TO_TEAM[category]
            changes.update({"category": category, "team": team, "needs_manual_triage": 0})
            hist.append({"at": now(), "event": "assigned", "category": category, "team": team,
                         "reason": reason, "by": actor})
            self.db.audit(actor, "complaint_assign", "complaint", complaint_id,
                          {"category": category, "team": team, "reason": reason})
        if status is not None:
            changes.update({"status": status, "status_reason": reason})
            hist.append({"at": now(), "event": f"status:{status}", "reason": reason, "by": actor})
            self.db.audit(actor, f"complaint_{status}", "complaint", complaint_id, {"reason": reason})
        changes["history"] = hist
        self.db.update("complaints", "complaint_id", complaint_id, changes)
        if regroup:
            # The ticket is now in a different category: check it against that
            # category's similar tickets, exactly as if it had arrived there.
            self._group_existing(complaint_id, actor)
        return self.get_complaint(complaint_id)

    def _group_existing(self, complaint_id: str, actor: str) -> str | None:
        """Incident suggestion for a ticket that is already stored (after it was
        moved to another category). Same similarity rule as for new tickets,
        over open tickets of that category within the window either side."""
        c = self.get_complaint(complaint_id)
        open_inc = {i["incident_id"] for i in self.db.query(
            "SELECT incident_id FROM incidents WHERE status NOT IN ('closed','rejected')")}
        if c["status"] not in ("open", "exception") or c["incident_id"] in open_inc:
            return None
        m, ts = self.complaint_model, pd.Timestamp(c["created_at_ist"])
        win = pd.Timedelta(hours=m.window_hours)
        others = self.db.query(
            "SELECT complaint_id, text_redacted, incident_id, created_at_ist FROM complaints "
            "WHERE category=? AND complaint_id!=? AND created_at_ist>=? AND created_at_ist<=? "
            "AND status IN ('open','exception') ORDER BY created_at_ist",
            (c["category"], complaint_id, _ts(ts - win), _ts(ts + win)))
        if not others:
            return None
        sims = m.similarity([c["text_redacted"]], [o["text_redacted"] for o in others])[0].tolist()
        groups = [o["incident_id"] if o["incident_id"] in open_inc else None for o in others]
        action, nbrs = m.decide_group(sims, groups)
        if action.startswith("join:"):
            incident_id = action[5:]
            self._link(complaint_id, incident_id, actor)
        elif action == "new":
            members = [others[k] for k in nbrs if not groups[k]]
            first = min([ts] + [pd.Timestamp(o["created_at_ist"]) for o in members])
            incident_id = self._create_incident(c["category"], c["team"], first, c["text_redacted"])
            for cid in [o["complaint_id"] for o in members] + [complaint_id]:
                self._link(cid, incident_id, "system")
        else:
            return None
        self._refresh_incident_window(incident_id)
        return incident_id

    def _refresh_incident_window(self, incident_id: str) -> None:
        w = self.db.one("SELECT MIN(created_at_ist) a, MAX(created_at_ist) b FROM complaints WHERE incident_id=?",
                        (incident_id,))
        self.db.update("incidents", "incident_id", incident_id,
                       {"first_ticket_at": w["a"], "last_ticket_at": w["b"], "updated_at": now()})

    def create_incident_from_tickets(self, complaint_ids: list[str], actor: str, reason: str | None = None) -> dict:
        """Staff group tickets they recognise as one problem (fewer than the
        automatic minimum, or across categories). Starts as a candidate, so the
        usual confirm -> ... -> close steps still apply."""
        ids = list(dict.fromkeys(complaint_ids or []))
        if len(ids) < 2:
            raise WorkflowError("Select at least 2 tickets to group")
        tickets = [self.get_complaint(i) for i in ids]
        open_inc = {i["incident_id"] for i in self.db.query(
            "SELECT incident_id FROM incidents WHERE status NOT IN ('closed','rejected')")}
        bad = [t["complaint_id"] for t in tickets if t["status"] not in ("open", "exception")]
        if bad:
            raise WorkflowError(f"Only open tickets can be grouped: {', '.join(bad)}")
        linked = [f"{t['complaint_id']} ({t['incident_id']})" for t in tickets if t["incident_id"] in open_inc]
        if linked:
            raise WorkflowError(f"Already part of an open incident: {', '.join(linked)}")
        cats = [t["category"] for t in tickets]
        category = max(set(cats), key=cats.count)
        team = config.CATEGORY_TO_TEAM.get(category, "Customer support")
        first = min(pd.Timestamp(t["created_at_ist"]) for t in tickets)
        incident_id = self._create_incident(category, team, first, tickets[0]["text_redacted"])
        for t in tickets:
            self._link(t["complaint_id"], incident_id, actor)
        self._refresh_incident_window(incident_id)
        self.db.audit(actor, "incident_create_manual", "incident", incident_id, {"tickets": ids, "reason": reason})
        return self.get_incident(incident_id)

    def get_complaint(self, complaint_id: str) -> dict:
        c = self.db.one("SELECT * FROM complaints WHERE complaint_id=?", (complaint_id,))
        if not c:
            raise WorkflowError(f"Complaint {complaint_id} not found", 404)
        return c

    # ======================================================================
    # Bills for staff and the customer portal
    # ======================================================================
    def get_bill(self, bill_id: str) -> dict:
        b = self.db.one("SELECT * FROM bills WHERE bill_id=?", (bill_id,))
        if not b:
            raise WorkflowError(f"Bill {bill_id} not found", 404)
        b["case"] = self.db.one("SELECT case_id, status, disposition, disposition_reason FROM risk_cases "
                                "WHERE case_id=?", (b["case_id"],)) if b["case_id"] else None
        b["questions"] = self.db.query("SELECT complaint_id, created_at_ist, text_redacted, team, status "
                                       "FROM complaints WHERE bill_id=? ORDER BY created_at_ist DESC", (bill_id,))
        return b

    def customer_bills(self, customer_id: str) -> list[dict]:
        """Bills as the customer sees them: one per billing month. Only released
        or corrected bills show amounts; a held draft is shown as 'being checked'
        with no amount, because it has not been issued."""
        rows = self.db.query("SELECT * FROM bills WHERE customer_id=? ORDER BY billing_month, created_at, bill_id",
                             (customer_id,))
        q = {r["bill_id"]: r["n"] for r in self.db.query(
            "SELECT bill_id, COUNT(*) n FROM complaints WHERE customer_id=? AND bill_id IS NOT NULL GROUP BY bill_id",
            (customer_id,))}
        by_month: dict[str, dict] = {}
        for r in rows:
            m = r["billing_month"]
            issued = r["status"] in ("released", "corrected")
            cur = by_month.get(m)
            if cur is None or (issued and not cur["issued"]):
                by_month[m] = {"row": r, "issued": issued}
        out = []
        for m in sorted(by_month, reverse=True):
            r, issued = by_month[m]["row"], by_month[m]["issued"]
            out.append(self._customer_bill_view(r, issued, q.get(r["bill_id"], 0)))
        return out

    @staticmethod
    def _customer_bill_view(r: dict, issued: bool, questions: int = 0) -> dict:
        p = r["payload"]
        base = {"bill_id": r["bill_id"], "billing_month": r["billing_month"],
                "status": ("corrected" if r["status"] == "corrected" else "issued") if issued else "being_checked",
                "question_count": questions}
        if not issued:
            return {**base, "amount_inr": None, "usage_kl": None}
        usage = float(p["billed_usage_kl"])
        rate, fixed = float(p["rate_inr_per_kl"]), float(p["fixed_charge_inr"])
        return {**base, "issued_on": str(p.get("draft_created_at_ist") or r["created_at"])[:10],
                "amount_inr": round(float(p["draft_amount_inr"]), 2), "usage_kl": round(usage, 3),
                "opening_reading_kl": p.get("opening_reading_kl"), "closing_reading_kl": p.get("closing_reading_kl"),
                "rate_inr_per_kl": rate, "fixed_charge_inr": fixed,
                "water_charge_inr": round(float(p["draft_amount_inr"]) - fixed, 2)}

    def customer_bill(self, customer_id: str, bill_id: str) -> dict:
        r = self.db.one("SELECT * FROM bills WHERE bill_id=? AND customer_id=?", (bill_id, customer_id))
        if not r:
            raise WorkflowError(f"Bill {bill_id} not found", 404)
        issued = r["status"] in ("released", "corrected")
        qs = self.db.query("SELECT complaint_id, created_at_ist, text_redacted, team, status, status_reason, history "
                           "FROM complaints WHERE bill_id=? AND customer_id=? ORDER BY created_at_ist DESC",
                           (bill_id, customer_id))
        return {**self._customer_bill_view(r, issued, len(qs)), "customer_id": customer_id, "questions": qs}

    def customer_complaints(self, customer_id: str) -> list[dict]:
        return self.db.query("SELECT complaint_id, created_at_ist, bill_id, text_redacted, category, team, "
                             "incident_id, status, status_reason, history FROM complaints WHERE customer_id=? "
                             "ORDER BY created_at_ist DESC, complaint_id DESC", (customer_id,))

    def list_complaints(self, category=None, status=None, incident_id=None, limit=500) -> list[dict]:
        sql, args = "SELECT * FROM complaints WHERE 1=1", []
        for col, val in (("category", category), ("status", status), ("incident_id", incident_id)):
            if val:
                sql += f" AND {col}=?"
                args.append(val)
        return self.db.query(sql + " ORDER BY created_at_ist DESC LIMIT ?", (*args, limit))

    def list_incidents(self, status=None) -> list[dict]:
        sql = ("SELECT i.*, (SELECT COUNT(*) FROM complaints c WHERE c.incident_id=i.incident_id) AS ticket_count "
               "FROM incidents i")
        args = ()
        if status:
            sql, args = sql + " WHERE status=?", (status,)
        return self.db.query(sql + " ORDER BY created_at DESC", args)

    def get_incident(self, incident_id: str) -> dict:
        inc = self.db.one("SELECT * FROM incidents WHERE incident_id=?", (incident_id,))
        if not inc:
            raise WorkflowError(f"Incident {incident_id} not found", 404)
        inc["tickets"] = self.list_complaints(incident_id=incident_id)
        inc["ticket_count"] = len(inc["tickets"])
        inc["audit"] = self.db.query("SELECT * FROM audit_log WHERE entity_type='incident' AND entity_id=? "
                                     "ORDER BY id", (incident_id,))
        return inc

    INCIDENT_FLOW = {
        "confirm": ({"candidate"}, "confirmed"),
        "reject": ({"candidate", "confirmed"}, "rejected"),
        "start_investigation": ({"confirmed"}, "investigating"),
        "mark_fixed": ({"investigating"}, "fixed"),
        "verify_fix": ({"fixed"}, "verified"),
        "close": ({"verified"}, "closed"),
    }

    def update_incident(self, incident_id: str, action: str, actor: str, reason: str | None = None,
                        team: str | None = None, add_tickets: list[str] | None = None,
                        remove_tickets: list[str] | None = None, exception_tickets: list[str] | None = None,
                        notify_customers: bool = False, message: str | None = None) -> dict:
        inc = self.get_incident(incident_id)
        details: dict = {"action": action, "reason": reason}
        changes: dict = {"updated_at": now()}

        if action == "edit":   # link management / reassignment without a status change
            pass
        elif action in self.INCIDENT_FLOW:
            allowed, new_status = self.INCIDENT_FLOW[action]
            if inc["status"] not in allowed:
                raise WorkflowError(f"Cannot '{action}' an incident in status '{inc['status']}'", 409)
            if action in ("reject", "mark_fixed") and not (reason and reason.strip()):
                raise WorkflowError(f"A reason / note is required to '{action}'")
            changes["status"] = new_status
            details["from"], details["to"] = inc["status"], new_status
            if action == "mark_fixed":
                changes["resolution_note"] = reason
        else:
            raise WorkflowError(f"Unknown action '{action}'. Use edit or one of {sorted(self.INCIDENT_FLOW)}")

        if team:
            changes["team"] = team
            details["team"] = team
        for t in add_tickets or []:
            self._link(t, incident_id, actor)
        for t in remove_tickets or []:
            self._link(t, None, actor)
        if add_tickets or remove_tickets:
            details["added"], details["removed"] = add_tickets or [], remove_tickets or []
        for t in exception_tickets or []:
            c = self.db.one("SELECT * FROM complaints WHERE complaint_id=? AND incident_id=?", (t, incident_id))
            if c:
                self.db.update("complaints", "complaint_id", t, {
                    "status": "exception", "status_reason": reason or "kept open as exception",
                    "history": c["history"] + [{"at": now(), "event": "marked_exception", "by": actor}]})
        if exception_tickets:
            details["exceptions"] = exception_tickets

        if action == "reject":  # tickets stay open individually
            for t in inc["tickets"]:
                self._link(t["complaint_id"], None, actor)

        if action == "close":
            closed, notified = [], set()
            for t in self.list_complaints(incident_id=incident_id):
                if t["status"] != "open":     # exceptions / spam stay as they are
                    continue
                hist = t["history"] + [{"at": now(), "event": "closed_with_incident", "incident_id": incident_id,
                                        "by": actor}]
                self.db.update("complaints", "complaint_id", t["complaint_id"],
                               {"status": "closed", "status_reason": f"resolved via {incident_id}", "history": hist})
                closed.append(t["complaint_id"])
                if notify_customers and t["customer_id"] and t["customer_id"] not in notified:
                    self._queue_notification(
                        t["customer_id"], message or f"The {inc['category']} issue you reported (ticket "
                                                     f"{t['complaint_id']}, incident {incident_id}) has been fixed. "
                                                     f"Thank you for your patience.",
                        "incident", incident_id, actor)
                    notified.add(t["customer_id"])
            details["closed_tickets"], details["customers_notified"] = closed, sorted(notified)

        self.db.update("incidents", "incident_id", incident_id, changes)
        self.db.audit(actor, f"incident_{action}", "incident", incident_id, details)
        return self.get_incident(incident_id)

    # ======================================================================
    # Forecast & customer view
    # ======================================================================
    def forecast(self, customer_id: str, as_of=None, days: int = 7) -> dict:
        if customer_id not in set(self.customers["customer_id"]):
            raise WorkflowError(f"Unknown customer_id {customer_id}", 404)
        as_of = pd.Timestamp(as_of or config_demo_as_of()).normalize()
        if as_of < self.daily["date"].min() + pd.Timedelta(days=14) or as_of > self.daily["date"].max():
            raise WorkflowError("as_of must be within the available meter history (2025-01-15 .. 2025-12-31)")
        fc = self.forecaster.forecast(self.daily, customer_id, as_of, days)
        est = self.forecaster.estimate_month(self.daily, self.history, customer_id, as_of, self.tariffs)
        return {"customer_id": customer_id, "as_of": str(as_of.date()), "method": self.forecaster.chosen,
                "next_days": [{"date": str(r.date.date()), "predicted_kl": r.predicted_kl} for r in fc.itertuples()],
                "month_estimate": est, "model_version": self.forecaster.model_version}

    def customer_summary(self, customer_id: str, as_of=None) -> dict:
        as_of = pd.Timestamp(as_of or config_demo_as_of()).normalize()
        d = self.daily[(self.daily["customer_id"] == customer_id) & (self.daily["date"] <= as_of)]
        trend = d.tail(60)
        last24 = self.history[(self.history["customer_id"] == customer_id)
                              & (self.history["timestamp_ist"] > as_of + pd.Timedelta(hours=23) - pd.Timedelta(hours=24))
                              & (self.history["timestamp_ist"] <= as_of + pd.Timedelta(hours=23))]
        verified = self.db.query("SELECT case_id, case_type, alert_type, first_event_at, last_event_at, status, "
                                 "recommended_action FROM risk_cases WHERE customer_id=? AND status IN "
                                 "('confirmed','inspection_requested','resolved') ORDER BY case_id DESC",
                                 (customer_id,))
        notes = self.db.query("SELECT * FROM notifications WHERE customer_id=? ORDER BY id DESC", (customer_id,))
        return {
            "customer_id": customer_id, "customer_type": self._ctype(customer_id), "as_of": str(as_of.date()),
            "current": {"last_24h_kl": round(float(last24["usage_kl"].sum()), 3),
                        "last_7d_kl": round(float(d.tail(7)["usage_kl"].sum()), 3),
                        "avg_daily_30d_kl": round(float(d.tail(30)["usage_kl"].mean()), 3)},
            "trend": [{"date": str(r.date.date()), "usage_kl": None if pd.isna(r.usage_kl) else round(r.usage_kl, 3)}
                      for r in trend.itertuples()],
            "forecast": self.forecast(customer_id, as_of),
            "verified_alerts": verified, "notifications": notes,
        }

    # ======================================================================
    # Dashboard
    # ======================================================================
    def dashboard(self) -> dict:
        q = lambda sql: self.db.one(sql)["n"]  # noqa: E731
        bills_total = q("SELECT COUNT(*) n FROM bills")
        complaints_total = q("SELECT COUNT(*) n FROM complaints")
        return {
            "open_risk_cases": q("SELECT COUNT(*) n FROM risk_cases WHERE status IN ('open','confirmed','inspection_requested')"),
            "open_billing_cases": q("SELECT COUNT(*) n FROM risk_cases WHERE case_type='billing' AND status IN ('open','confirmed')"),
            "open_consumption_cases": q("SELECT COUNT(*) n FROM risk_cases WHERE case_type='consumption' AND status IN ('open','confirmed','inspection_requested')"),
            "drafts_validated": bills_total,
            "drafts_on_hold": q("SELECT COUNT(*) n FROM bills WHERE status='on_hold'"),
            "errors_caught_before_publication": q("SELECT COUNT(*) n FROM bills WHERE error_type!='normal'"),
            "complaints": complaints_total,
            "complaints_per_1000_bills": round(1000 * complaints_total / bills_total, 1) if bills_total else None,
            "manual_triage": q("SELECT COUNT(*) n FROM complaints WHERE needs_manual_triage=1 AND status='open'"),
            "open_incidents": q("SELECT COUNT(*) n FROM incidents WHERE status NOT IN ('closed','rejected')"),
            "candidate_incidents": q("SELECT COUNT(*) n FROM incidents WHERE status='candidate'"),
            "open_complaints": q("SELECT COUNT(*) n FROM complaints WHERE status='open'"),
            "bill_questions_open": q("SELECT COUNT(*) n FROM complaints WHERE status='open' AND bill_id IS NOT NULL"),
            "readings_ingested": q("SELECT COUNT(*) n FROM readings"),
            "quarantined_readings": q("SELECT COUNT(*) n FROM quarantine"),
            "notifications_queued": q("SELECT COUNT(*) n FROM notifications"),
            "complaints_by_team": self.db.query("SELECT team, COUNT(*) n FROM complaints GROUP BY team"),
        }


_GREETING = re.compile(r"^(hello|hi team|hi|dear team|please help)[,.!]?\s*", re.I)
_CLOSING = re.compile(r"\s*(thank you|thanks|kindly resolve this|please check)[.!]?$", re.I)


def core_phrase(text: str) -> str:
    """Strip greetings / sign-offs so incident titles show the actual issue."""
    t = _GREETING.sub("", text.strip())
    return _CLOSING.sub("", t).strip() or text


def config_demo_as_of() -> str:
    import os
    return os.environ.get("SW_DEMO_AS_OF", "2025-12-15")
