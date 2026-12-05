# Smart Water Management

An implementation of **Smart Water Design V2** ([input/Smart_Water_Design_V2 (1).docx](input/)). It adds an AI/ML layer to a water-billing portal, with the goal of preventing avoidable complaints and reducing support workload:

| Capability (design §1) | What is implemented |
|---|---|
| **Proactive risk detection** | Deterministic draft-bill validation against trusted meter boundaries and tariffs, plus a per-customer Isolation Forest with percentile/sustained-usage rules on hourly readings |
| **Complaint classification & grouping** | TF-IDF + Logistic Regression routing to teams, and incident suggestion from cosine similarity, shared error codes and affected service within a time window |
| **Forecasting & bill estimate** | Seasonal-naive vs pooled XGBoost (the better model on validation is kept), recursive 7-day forecast, month-end usage and bill estimate with an uncertainty range |
| **Review workflow** | Risk cases, alert merging, confirm / correct / dismiss with reason, incident lifecycle, collective ticket closure, approved notifications, audit log |
| **Integration** | FastAPI service (every endpoint in design §7) and a SAP UI5 (OpenUI5) app: a CRM-style staff workspace and a customer portal with bills and bill questions |
| RAG FAQ assistant | Future scope (not built), as the design specifies |

ML only recommends. Authorised staff approve corrections, notifications and ticket closures. The billing and complaint systems stay the source of truth.

> All data is synthetic, and the results below come from a prototype. They do not prove a reduction in complaints (design §1, "Success measures").

---

## 1. Quick start

Prerequisites: **Python 3.12** (3.13 also works; 3.15 is too new for the ML wheels) and macOS/Linux. On macOS, XGBoost also needs the OpenMP runtime: `brew install libomp`. Chrome and Node are needed only for the optional UI smoke test.

```bash
cd smart-water-management
make setup          # creates .venv with pinned requirements
make train          # EDA + trains/evaluates all models (~30 s) -> models/, reports/
make test           # 35 unit + API tests
make replay         # replays the CSVs through the API into smart_water.db (~70 s)
make serve          # http://127.0.0.1:8811/ui/  (API docs at /docs)
```

The default port is 8811. To use another one: `make serve PORT=9000`.

Open **http://127.0.0.1:8811/ui/**. The start page asks **"Who are you?"**: pick Administrator, Billing team, Support team or a customer account. Section 6 walks through the app.

Without `make`:

```bash
python3.12 -m venv .venv && .venv/bin/pip install -r requirements.txt
.venv/bin/python -m smart_water.train
.venv/bin/python -m pytest -q
.venv/bin/python -m smart_water.replay
.venv/bin/uvicorn smart_water.api:app --port 8811
```

### What `make replay` does

It plays the records back in timestamp order through the REST API to simulate live ingestion (design §2: "replay records by timestamp"):

- hourly readings for 1–21 Nov 2025 (raw, so duplicates and gaps exercise validation)
- every draft bill and complaint up to 21 Nov

Afterwards it compares the outcomes with the label files, which the pipeline never reads. Everything it finds is left **waiting for review**, so you can work through it in the app: 22 alerts (14 held bills, 8 usage alerts), 42 complaints to sort, and the 12 Nov incident at step 1.

`make replay-demo` (`--demo-workflow`) also runs a few example staff decisions afterwards. Expected output:

```
Replay finished in ~70s with 0 API errors
Against held-out labels:
  consumption: {'labelled_episodes': 8, 'episodes_with_case': 7, 'cases': 8, 'cases_matching_label': 8}
  billing:     {'drafts': 108, 'labelled_errors': 14, 'held': 14, 'errors_held': 14, 'false_holds': 0}
  incident:    {'incident_id': 'INC-20251112-001', 'status': 'candidate', 'tickets': 37, 'label_breakdown': {'INC-PORTAL-01': 36, 'nan': 1}}
Workflow demo:
  - billing case 14 -> resolved (bill B0042 corrected)
  - consumption case 22 -> inspection_requested
  - consumption case 15 -> dismissed
  - incident INC-20251112-001 -> closed; 37 tickets closed together
  - 12 approved notifications queued
```

Options: `--start/--end` (readings window), `--events-from`, `--customers C001,C002`, `--url http://127.0.0.1:8811` (replay against a running server), `--no-reset`.

---

## 2. Architecture

```
CSV records ──replay──▶ POST /readings ─▶ validate ─▶ usage ─▶ Isolation Forest + rules ─┐
                        POST /bills/validate ─▶ trusted boundaries + tariff checks ──────┤─▶ risk cases ─▶ GET/PATCH /risks
                        POST /complaints ─▶ PII scrub ─▶ classify/route ─▶ similarity ───┘─▶ incidents  ─▶ GET/PATCH /incidents
                        GET  /forecast/{id} ─▶ seasonal naive / XGBoost ─▶ tariff engine
                                    │
                              SQLite (risk cases, bills, complaints, incidents,
                              notifications, audit log)            ◀── SAP UI5 admin & customer views
```

| Module | Responsibility |
|---|---|
| [smart_water/config.py](smart_water/config.py) | Paths, chronological splits, thresholds, team routing, demo API keys/roles |
| [smart_water/data.py](smart_water/data.py) | Loading, validation, dedupe/quarantine, usage, missing-interval flags, daily aggregation, month-end boundaries, complaint text normalisation and PII scrubbing |
| [smart_water/billing.py](smart_water/billing.py) | Tariff engine and deterministic draft validation (+ robust-z "unusual but valid" check) |
| [smart_water/anomaly.py](smart_water/anomaly.py) | Per-customer features, Isolation Forest, spike/sustained rules, evaluation, threshold tuning |
| [smart_water/complaints.py](smart_water/complaints.py) | Classifier, routing/triage, similarity (TF-IDF + error code + affected service), causal incident grouping, metrics |
| [smart_water/forecasting.py](smart_water/forecasting.py) | Features, seasonal naive, XGBoost, recursive forecast, backtests, month-end estimate and interval |
| [smart_water/eda.py](smart_water/eda.py) | Descriptive checks and figures (design §3) |
| [smart_water/train.py](smart_water/train.py) | Pipeline in the design's build order; writes `models/*.joblib` and `reports/metrics.json` |
| [smart_water/db.py](smart_water/db.py) | SQLite schema and helpers |
| [smart_water/services.py](smart_water/services.py) | Review workflow: ingestion, case merging, dispositions, incidents, notifications, audit |
| [smart_water/api.py](smart_water/api.py) | FastAPI app, role-based access, serves the UI at `/ui` |
| [smart_water/replay.py](smart_water/replay.py) | End-to-end replay and label comparison |
| [webapp/](webapp/) | SAP UI5 app (OpenUI5 from CDN, XML views, no build step) |
| [tests/](tests/) | Data, billing, model and API/workflow tests |
| [scripts/ui_smoke_test.mjs](scripts/ui_smoke_test.mjs) | Headless-Chrome UI test with real clicks |

---

## 3. How each part works

### 3.1 Preprocessing (design §3)
1. Parse IST timestamps and validate customer IDs against the tariff table.
2. Remove exact duplicates (30) and **quarantine** conflicting readings (same customer and hour, different value; none in the supplied files).
3. Sort, then set usage = reading − previous reading, **only across exactly one hour**. Missing values (216), gaps and negative usage are flagged, not filled.
4. Daily totals: a day is *complete* when all 24 hourly usages are valid. Otherwise the day-boundary difference is used, so missing hourly values do not invalidate the total.
5. Billing boundaries are the month-end 23:00 readings. The supplied bills' opening/closing values match these exactly.
6. Complaints: e-mails, phone and account numbers are scrubbed; text is lower-cased with whitespace collapsed; error codes (`ERR-504`) and negations are **kept**; dedupe is **by ticket ID only**.

### 3.2 Billing risk: deterministic first (design §4B)
For each draft: trusted tariff → duplicate draft for the same cycle → trusted opening/closing boundaries → billed usage = closing − opening → rate and fixed charge → **expected = usage × trusted rate + fixed** (never the draft amount), compared within an INR 1 tolerance. Failed checks are classified as `overcharge`, `undercharge`, `duplicate_fixed_charge`, `incorrect_usage`, `incorrect_tariff`, `missing_boundary`, `unknown_tariff` or `duplicate_bill`, and the draft is **held**.

Arithmetically valid drafts then get a robust z-score against the customer's own trusted monthly history (|z| ≥ 3.5). A flagged draft is released but opens a **consumption-risk** case ("investigate meter and usage; do not automatically change the bill").

| Design example | Result |
|---|---|
| 100 kL, expected INR 8,500, draft INR 12,000 | `hold`, `overcharge` → Billing |
| 200 kL, draft = expected INR 16,500, usual 100 kL | `release_with_consumption_risk` |
| normal usage, matching bill | `release` |

(Each is a unit test in [tests/test_billing.py](tests/test_billing.py).)

### 3.3 Consumption risk (design §4A)
Features per hourly reading: current usage, previous-hour usage, trailing 24-hour mean, hour, weekend flag, deviation from the customer's historical same-hour median, and a 6-hour mean of that deviation (added to catch slow leaks). Each customer gets its own Isolation Forest trained on Jan–Aug. Three signals combine:
- **spike**: same-hour robust z > `spike_z`
- **sustained elevated usage**: 6-hour mean deviation z > `sustained_z`, with every hour above normal
- **unusual pattern**: Isolation Forest score above the `if_percentile` of the customer's own training scores

Thresholds are grid-searched on Sep–Oct (objective: F1 + event recall − alert-fatigue penalty) and reported on Nov–Dec. Consecutive alerts within 6 h **merge into one case**. Every case stores its score, reasons, evidence and model version.

### 3.4 Complaints (design §5)
- **Classify and route:** TF-IDF (1–2 grams, stop words kept for negation) + Logistic Regression. Categories map to teams: billing → Billing, meter → Meter operations, supply → Field operations, portal → IT support, general → Customer support. Confidence < 0.60 or urgent keywords (burst, flooding, no water, …) → **manual triage**.
- **Group:** within the same predicted category and a 24 h window, similarity = max(TF-IDF cosine, 1.0 for a shared error code, 0.6 for the same *affected service*). A ticket **joins** an open candidate incident if it is similar to a member; otherwise it **starts** one only when ≥ 4 similar tickets arrived in the window (min group size 5). Batch evaluation and the live API use the same function. The admin confirms the incident.
- **Resolve collectively:** `candidate → confirmed → investigating → fixed → verified → closed`. Closing closes every *open* linked ticket and queues approved notifications. Exceptions, spam and duplicates keep their status, each with a reason, and each ticket keeps its own history.

### 3.5 Forecasting and bill estimate (design §6)
Target: daily kL. Features: lags 1/7/14, trailing 7-day mean (shifted), weekday, month, customer ID and type (categorical). Models: seasonal naive vs pooled XGBoost, with train Jan–Aug, validation Sep–Oct and test Nov–Dec, backtested from 8 origins. Multi-day forecasts are recursive: predictions feed later lags. **The simpler model is kept if XGBoost does not beat it on validation**, and in this data it does not.

Estimated month = actual month-to-date + predicted remaining days, run through the tariff engine (e.g. 175 kL × 80 + 500 = INR 14,500). The range comes from validation-period month-end errors. Every estimate shows its date and is labelled "Estimate only — not an issued bill".

---

## 4. Results (from `reports/metrics.json`)

| Area | Metric | Value |
|---|---|---|
| Data quality | raw rows / duplicates / missing / clean hourly rows | 105,150 / 30 / 216 / 105,120 |
| **Draft bills** (all 132) | errors held / labelled errors | **17 / 17** (detection rate 1.0) |
| | false holds | **0** |
| | error type correct; expected amount matches label | 17/17; 132/132 |
| **Consumption risk** (test Nov–Dec) | hourly precision / recall / F1 | **1.00 / 0.84 / 0.91** |
| | events detected: leaks / spikes | 10/10 / 22/23 |
| | false-alert episodes per customer-day | 0.0 |
| | tuned thresholds | spike_z 4, sustained_z 1.0, IF percentile 0.999 |
| **Complaints** (test Oct–Dec, n=226) | macro F1 / routing accuracy | 1.00 / 1.00 |
| | grouping pairwise precision / recall | 0.946 / 1.00 (1 incident; the extra ticket is a portal complaint from the previous evening) |
| **Forecast** (test Nov–Dec) | 7-day WAPE: seasonal naive / XGBoost | **0.067** / 0.068 → naive chosen |
| | month-end estimate WAPE (days 7 / 14 / 21) | 0.032 / 0.019 / 0.011 |
| | month-end interval coverage (80% nominal) | 0.67 (under-covers; see limitations) |

Most hourly misses are the first hours of a leak, before the 6-hour sustained rule fires.

Figures in [reports/figures/](reports/figures/): hourly profile by customer type, daily trends, bill differences, complaints by category/hour, the 12 Nov incident spike, and labelled events for one office customer. [reports/bill_validation.csv](reports/bill_validation.csv) holds the per-draft decisions.

---

## 5. API

Interactive documentation: **http://127.0.0.1:8811/docs**. Every request needs the header `X-API-Key`.

| Key | Role | Can |
|---|---|---|
| `admin-demo-key` | admin | everything |
| `billing-demo-key` | billing | validate bills, review risk cases, answer/close tickets (bill questions), view |
| `support-demo-key` | support | log complaints, sort/close tickets, incidents, review risk cases, view |
| `customer-c001-key` … `customer-c012-key` | customer | own bills, forecast and summary; file own complaints and questions about own bills |

Design endpoints:

| Endpoint | Purpose |
|---|---|
| `POST /readings` | Validate a reading (idempotent by `event_id`; conflicts quarantined); score; create or merge a risk case |
| `POST /bills/validate` | Check a draft against trusted readings and tariffs; hold and open a case if wrong. `?dry_run=true` only reports the outcome (stores nothing) |
| `POST /complaints` | Classify, route, suggest an incident. Optional `bill_id` links a question to a bill (customers: own bills only) |
| `GET /risks` | Review queue (filters `status`, `case_type`, `customer_id`), severity first |
| `PATCH /risks/{id}` | `confirm` · `request_inspection` · `correct` (billing only) · `resolve` · `dismiss` (reason required), optional `notify_customer` |
| `GET /forecast/{customer_id}` | 7-day forecast + month estimate (`as_of`, `days`) |
| `PATCH /incidents/{id}` | `confirm` · `reject` · `start_investigation` · `mark_fixed` · `verify_fix` · `close`, or `edit` (team, add/remove/exception tickets), optional `notify_customers` |

Supporting endpoints:

| Endpoint | Purpose |
|---|---|
| `GET /complaints`, `GET /complaints/{id}` | Ticket list and one ticket with its history |
| `PATCH /complaints/{id}` | `category` assigns the ticket to that team (finishes manual triage) and re-checks incident grouping in that category; `status` = `closed` · `open` · `spam` · `duplicate` · `irrelevant`. `reason` is always required; when closing, it is the reply the customer sees |
| `GET /bills`, `GET /bills/{id}` | Drafts with amounts and status; one draft with its checks, case and customer questions |
| `GET /customers/{id}/bills` | The customer's bills, one per month. Held drafts appear as `being_checked` with no amount (not issued) |
| `GET /customers/{id}/bills/{bill_id}` | One bill with its breakdown (readings, usage, rate, fixed charge) and the customer's questions about it |
| `GET /customers/{id}/complaints` | The customer's own requests, status and replies |
| `GET /customers`, `/customers/{id}/summary` | Customer list; usage, trend, forecast, verified alerts, messages |
| `POST /incidents` | Staff group selected open tickets (`complaint_ids`, ≥ 2) into a new candidate incident |
| `GET /risks/{id}`, `/incidents`, `/incidents/{id}` | Details for the review screens |
| `GET /dashboard`, `/notifications`, `/audit`, `/model-metrics`, `/health`, `/whoami` | Counts, approved messages, activity log, test results |

Examples:

```bash
K='X-API-Key: admin-demo-key'; H='Content-Type: application/json'

# Test an overcharged draft (B0003) without saving it -> hold, "overcharge", expected INR 78,739.04.
# (Without ?dry_run=true it is stored, and a new id for a month that already has a draft is a "duplicate_bill".)
curl -s -X POST 'localhost:8811/bills/validate?dry_run=true' -H "$K" -H "$H" -d '{"bill_id":"B0003","customer_id":"C001",
 "billing_month":"2025-04","opening_reading_kl":3651.015,"closing_reading_kl":4629.003,"billed_usage_kl":977.988,
 "rate_inr_per_kl":80,"fixed_charge_inr":500,"draft_amount_inr":98423.80}'

# Correct it (billing role) and queue an approved customer notification
curl -s -X PATCH localhost:8811/risks/<case_id> -H 'X-API-Key: billing-demo-key' -H "$H" \
 -d '{"action":"correct","reason":"Recomputed from trusted readings","notify_customer":true}'

# Classify a complaint
curl -s -X POST localhost:8811/complaints -H "$K" -H "$H" \
 -d '{"complaint_id":"Q9001","complaint_text":"Invoice PDF fails to open","customer_id":"C004"}'

# A customer asks about one of their bills, then lists their bills and requests
curl -s -X POST localhost:8811/complaints -H 'X-API-Key: customer-c001-key' -H "$H" \
 -d '{"complaint_id":"WEB9001","bill_id":"B0002","complaint_text":"My bill amount looks too high."}'
curl -s localhost:8811/customers/C001/bills -H 'X-API-Key: customer-c001-key'
curl -s localhost:8811/customers/C001/complaints -H 'X-API-Key: customer-c001-key'

# Forecast and bill estimate as a customer
curl -s 'localhost:8811/forecast/C001?as_of=2025-12-15' -H 'X-API-Key: customer-c001-key'
```

---

## 6. Using the app (SAP UI5)

Open **http://127.0.0.1:8811/ui/**. It is served by the API, loads OpenUI5 from `sdk.openui5.org` (the browser needs internet access), and needs no build step.

### Layout

- **Start page ("Who are you?")**: pick a role. This is a demo, so there are no passwords. **Switch user** (top right) brings you back here at any time.
- **Left sidebar**: one entry per screen, with the number of waiting items in brackets. **Help: how to use** at the bottom gives step-by-step instructions for the current role.
- **Every screen** opens with a blue box explaining what the screen is for and what to do on it.
- **Plain language throughout**: e.g. "Amount is higher than it should be" instead of `overcharge`, and "On hold – not sent" instead of `on_hold`. Technical details are still available behind a "Technical details" panel.

### Staff workspace

| Sidebar entry | What you do there | Who sees it |
|---|---|---|
| **Home – today's work** | To-do cards with counts ("Bills held because they look wrong", "Possible leaks", "Complaints that need sorting", "Incidents"). Each card's button opens exactly those items | all staff |
| **Alerts to review** | Filter by *To do / In progress / Done* and *Wrong bills / Unusual water use*. An alert opens as one page with three numbered steps: **1. What the system found**, **2. The numbers** (draft vs correct amount, every check ✓/✗; or usage vs normal for that hour), **3. Your decision**. Pick one option, each with an explanation of what will happen; the reason box and customer message appear when needed. Then **Go to the next alert** | admin, billing, support |
| **Bills** | Every draft with its check result and status (*On hold – not sent*, *Corrected – then sent*, *Approved – sent*). Click a bill to see all checks and the customer's questions. **Test a draft bill** shows how the system would judge any draft, without saving it | admin, billing |
| **Complaints** (billing: **Customer questions**) | Filters: *Needs sorting*, *Questions about a bill*, *All open*, *Closed*, plus team. Click a ticket to **send it to a team**, **reply to the customer and close it** (the reply appears in the customer portal), or close it as duplicate / spam / not relevant. Every change needs a reason and is kept in the ticket history. Sending a ticket to a team also checks it against that team's similar open tickets, and suggests or joins an incident if there are now 5 or more. **Group selected into an incident**: tick tickets about the same problem and create an incident yourself (any number ≥ 2). **Log a new complaint** is for phone or email reports | admin, billing, support (grouping: admin, support) |
| **Incidents** | A progress bar (*Suggested → Confirmed → Investigating → Fixed → Fix verified → Closed*) and one box with **the single next step** and one button. Tick tickets to keep them open (exception) or remove them. Closing closes every open ticket and messages each affected customer | admin, support |
| **Messages to customers** | Every message staff approved (queued only; nothing is emailed or texted) | all staff |
| **Activity log** | Who did what, when and why; *Staff decisions* or *Everything* | all staff |
| **How well it works** | Test results in plain words, with their caveats | admin |

### Customer portal

| Sidebar entry | What the customer sees |
|---|---|
| **My overview** | Water used (last 7 days and daily average), expected use this month, **estimated bill with a likely range ("Estimate only – not a bill")**, latest bill, a 60-day chart with the 7-day forecast, and alerts our team has verified |
| **My bills** | Every bill, one per month: amount, water used, status. A draft that is still held shows as *Being checked – not issued yet*, with no amount |
| **Bill page** (click a bill) | How the bill was calculated (start and end reading → water used × price + fixed charge = total), a note if the bill was corrected before issue, the customer's questions about this bill with our replies, and **Ask a question about this bill** |
| **Ask a question** | Pick a topic (amount too high, usage looks wrong, charged twice, can't download, something else), optionally add details, then Send. The question is linked to the bill and routed (normally to Billing), and the customer gets a request number |
| **My questions & requests** | All requests with status (*We're working on it* / *Answered / resolved*) and our reply. **Report a problem** covers anything not about a bill (no water, leak, meter, website) |
| **Messages from us** | Approved messages, e.g. "your bill was corrected before issue" or "the problem you reported is fixed" |

### Try it in 5 minutes

1. **Billing team** → Home → **Review bill alerts** → **Review** → pick **Correct the bill and send it** → write a reason → Submit.
2. **Switch user** → **Customer** (the same customer) → **My bills** → open that bill. It shows the corrected amount and how it was worked out → **Ask a question about this bill** → Send.
3. **Switch user** → **Billing team** → **Answer questions** → open the question → **Reply to the customer and close** → type a reply → Save.
4. **Switch user** → the customer → **My questions & requests**: your reply is shown.
5. **Support team** → **Incidents** → open **INC-20251112-001** → follow the single blue button through the five steps → 37 tickets close together.

### End-to-end UI test

With the server running, this runs the flow above (plus sorting a complaint) by clicking through the real UI in headless Chrome. It changes the demo database, so run `make replay` afterwards for a clean one.

```bash
make ui-test        # -> 19 checks, "UI SMOKE TEST PASSED"
```

---

## 7. Configuration

Environment variables: `SW_DATA_DIR`, `SW_MODELS_DIR`, `SW_REPORTS_DIR`, `SW_DB_PATH`, `SW_MIN_CONFIDENCE` (0.60), `SW_GROUP_WINDOW_HOURS` (24), `SW_GROUP_MIN_SIZE` (5), and `SW_DEMO_AS_OF` (2025-12-15, the default "today" for forecasts, because the data ends on 31 Dec 2025). Other thresholds are in [smart_water/config.py](smart_water/config.py). Bump `MODEL_VERSION` when retraining for a pilot.

To reset the demo database, stop the server and rerun `make replay` (or delete `smart_water.db*`).

---

## 8. Limitations and next steps

- **Synthetic data.** Complaint templates repeat, so a perfect classifier score says nothing about real text. There is only **one** labelled incident, so the grouping threshold was tuned on the same incident it is scored on (optimistic). Billing errors are all arithmetic, so the "unusual but valid" bill check has no labelled target.
- **Complaints per 1,000 bills** looks huge (thousands) because synthetic complaint volume is not tied to bills. Measure it against a historical baseline or pilot.
- **Forecast interval under-covers** (67% vs 80% nominal) because Nov–Dec contains simulated leaks and holiday effects that are absent from the calibration months. Calibrate on more history, or use conformal intervals per horizon.
- **Leak detection** needs about 6 hours of sustained elevation, so the first hours of a leak are missed by design.
- **Production gaps:** demo API keys stand in for SSO/OAuth; SQLite would become the application database; notifications are only *queued* (no delivery); a live meter feed would replace the replay.
- **Future scope (design):** sentence embeddings for grouping, and a RAG FAQ assistant over approved tariff, billing and troubleshooting documents, with citations and escalation.

See [docs/DESIGN_REVIEW.md](docs/DESIGN_REVIEW.md) for the review of the design document and the decisions taken where it left gaps.
