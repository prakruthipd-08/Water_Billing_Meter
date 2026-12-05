# Design review: Smart Water Design V2

This review compares the design document ([input/Smart_Water_Design_V2 (1).docx](../input/)) with the supplied data, and records every decision taken where the document was silent or ambiguous.

## 1. Claims checked against the data

| Design statement | Check | Result |
|---|---|---|
| 105,150 raw readings, 30 duplicates, 216 missing | `tests/test_data.py` | ✅ exact |
| 12 commercial customers (hotel, office, restaurant, hospital) | tariff file | ✅ 3 of each type; all at INR 80/kL + INR 500 |
| Hourly labels: 102,816 normal / 2,160 leak / 144 spike | label file | ✅ exact (105,120 = 12 × 8,760 deduplicated hours) |
| Bill errors: normal 115, overcharge 7, incorrect_usage 5, undercharge 3, duplicate_fixed_charge 2 | label file | ✅ exact |
| Complaints: portal 138, general 119, supply 115, billing 114, meter 114 | label file | ✅ exact |
| 36 portal tickets share one incident on 12 Nov | label file | ✅ 36 tickets, all on 12 Nov (normal portal volume is ≤ 2/day) |
| January excluded because the preceding boundary is unavailable | bills | ✅ boundaries are month-end 23:00 readings; bills run Feb–Dec (132 = 12 × 11) |
| "Missing boundaries are skipped" | bills | ℹ️ No boundary is actually missing, so the skip path never runs; it is covered by a unit test |

## 2. Findings

1. **Every injected bill error is detectable by arithmetic alone.** `incorrect_usage` drafts bill a usage different from closing − opening; the others differ in amount by a fixed charge or a multiplier. The design's "deterministic validation first" is therefore enough: 17/17 caught with 0 false holds. The "ML for unusual but arithmetically valid bills" part has **no labelled target** in this data. It is implemented as a transparent robust z-score against the customer's own trusted history, rather than an opaque model.
2. **The design gives the anomaly detector no training period.** The forecasting splits (Jan–Aug / Sep–Oct / Nov–Dec) are reused, so thresholds are tuned on validation and reported on test, as §4 requires.
3. **Training data contains labelled leaks and spikes.** Isolation Forest is therefore fitted on contaminated history. Per-customer *percentile* scoring and robust same-hour statistics (median/IQR) keep this from distorting the baseline.
4. **Leaks are sustained ~36-hour baseline shifts.** The listed features (current usage, trailing mean, …) miss slow leaks on high-usage customers, so one feature was added: a 6-hour mean of the same-hour deviation, which drives the "sustained elevated usage" rule the design asks for.
5. **TF-IDF cosine alone cannot group the known incident.** Its tickets are paraphrases ("billing PDF fails to open", "unable to download my invoice", "portal will not load my bill") that share few words, giving pairwise recall of about 0.22. The design already allows "shared error code or affected service where available", so an affected-service lexicon and error-code matching were added. Recall is now 1.0 and precision 0.95.
6. **Single-link grouping over a time window chains across days.** It pulled in unrelated tickets from 9–11 Nov and created two false groups. It was replaced by a causal burst rule: start an incident only when ≥ 5 similar tickets arrive within the window, or join one that is already open. The same function runs in evaluation and in the live API.
7. **Only one labelled incident exists.** The similarity threshold cannot be validated on held-out data, so it is tuned on that incident and reported as optimistic (the design acknowledges this).
8. **Complaint templates repeat across train and test**, so macro F1 = 1.0 is expected and says nothing about real text. The time split is kept as the design asks.
9. **XGBoost does not beat seasonal naive** (validation WAPE 6.07% vs 5.85%; test 6.82% vs 6.66%). As the design instructs, the simpler model is kept. Weekly seasonality dominates this synthetic usage.
10. **Nov–Dec includes simulated leaks**, which inflate forecast error and make the month-end interval under-cover (67% vs 80% nominal). This is reported, not hidden.
11. **The flat tariff (same for all customers)** means the incorrect-tariff and unknown-tariff checks cannot be exercised by the supplied bills; unit tests cover them.
12. **The "Complaints per 1,000 issued bills" success measure** is not meaningful here: 600 synthetic complaints against 132 bills, and the design itself says complaints are not causally generated from bills.
13. **SAP UI5:** OpenUI5 (the open-source distribution) is used. Its chart library (`sap.viz`) is SAPUI5-only, so the customer trend chart is a lightweight SVG.
14. **Outdated statement:** "No models, APIs, notifications or UI have been implemented in this update" no longer holds. Notifications are *queued after approval*; delivery remains out of scope.

## 3. Decisions where the design left a gap

| Topic | Decision |
|---|---|
| Billing cycle boundary | Last hourly reading of the month (DD 23:00), matching the supplied bills |
| Amount tolerance | INR 1.00; usage/boundary tolerance 0.01 kL |
| Unusual-bill rule | Robust z (median/MAD) ≥ 3.5 against up to 12 prior trusted months, in either direction (low usage can mean a stuck meter) |
| Alert merging | Consecutive meter alerts within 6 h update the same open case |
| Case severity | Billing mismatch = high (draft held); spike or score ≥ 0.8 = high; otherwise medium |
| Low-confidence triage | Classifier confidence < 0.60 → manual triage |
| Urgent triage | Keyword list (burst, flooding, contamination, no water, supply stopped, …) → manual triage, high priority |
| Grouping window / minimum size | 24 h / 5 tickets; affected-service similarity 0.6; threshold tuned to 0.6 |
| Complaint split | Train ≤ 30 Sep, test Oct–Dec (the incident lands in test) |
| Serving models | Classifier refitted on all labelled tickets; forecaster refitted on Jan–Oct; detector trained on Jan–Aug |
| Forecast uncertainty | Empirical p10/p90 of relative error in the remaining-month forecast on validation |
| Roles | admin, billing, support, customer (customer keys scoped to one customer ID) |
| Disposition rules | Dismiss, resolve and correct require a reason; consumption cases can never change a bill; unresolved billing cases keep the draft on hold |
| Incident closure | Allowed only after `verify_fix`; closes only *open* linked tickets; exceptions stay open |
| Replay | Bills and complaints replayed from 1 Jan; hourly readings for a configurable window, using the raw file so duplicates and gaps hit validation |
| Customer bill visibility | Customers see issued bills only (released or corrected), one per month. A draft still on hold shows as "being checked" with no amount, because unresolved high-risk drafts must not be published |
| Bill questions | The design's complaint data has an optional bill ID; the portal lets a customer ask about one of *their own* bills (enforced server-side). The question is routed by the same classifier |
| Manual triage | "Low-confidence or urgent tickets go to manual triage" needs a way out: staff assign a category/team with a reason, which clears the flag. Closing a ticket needs a reply, which the customer sees |
| Ticket handling by Billing | Billing staff may answer and close tickets (permission `handle_ticket`), so bill questions routed to Billing can be finished by Billing |
| Correcting a bill | A correction also writes the trusted cycle readings into the bill, so the customer's breakdown (end − start × rate + fixed) adds up |
| Grouping after re-sorting | Grouping only compares tickets in the same category, so tickets the classifier spread across teams were never grouped. Assigning a ticket to a team now re-runs the same similarity rule in its new category (window either side, since the ticket is not new). Staff can also group selected tickets by hand (`POST /incidents`), e.g. a pattern of fewer than 5. Shared-service similarity alone (both mention "bill") meets the 0.6 threshold, so suggested groups can contain unrelated tickets; staff review them at step 1 |
| Testing a draft | `POST /bills/validate?dry_run=true` reports the outcome without storing anything (used by the staff "Test a draft bill" tool) |

## 4. Traceability: design section → implementation

| Design | Where |
|---|---|
| §2 data and joins; labels kept separate | `data.py` (separate label loaders; labels are joined only in `train.py` / `replay.py` evaluation) |
| §3 preprocessing and EDA | `data.py`, `eda.py`, `reports/figures/` |
| §4A consumption risk | `anomaly.py`, `services.ingest_reading` |
| §4B billing risk | `billing.py`, `services.validate_bill` |
| §4 review workflow, audit, model version | `services.py`, `db.py` (`audit_log`, `risk_cases.model_version`) |
| §5 classification, grouping, collective resolution | `complaints.py`, `services.submit_complaint / update_incident / update_complaint` |
| §6 forecasting and bill estimate | `forecasting.py`, `services.forecast / customer_summary` |
| §7 endpoints, roles, idempotent replay, approved notifications | `api.py`, `services.py`, `replay.py` |
| §7 SAP UI5 admin and customer views | `webapp/`: start page, staff workspace (`view/staff/`), customer portal (`view/customer/`), shared help page |
| §7 build order | `train.py` (steps 1–6), `api.py` (7), `replay.py` (8) |
