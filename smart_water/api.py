"""FastAPI service (design section 7).

Run:  uvicorn smart_water.api:app --reload
Docs: http://127.0.0.1:8000/docs      UI: http://127.0.0.1:8000/ui/
Auth: send header  X-API-Key: <key>   (demo keys in smart_water/config.py)
"""

from __future__ import annotations

import json
from contextlib import asynccontextmanager
from typing import Literal

from fastapi import Depends, FastAPI, Header, HTTPException, Query, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from . import __version__, config
from .db import Database
from .services import SmartWaterService, WorkflowError

_state: dict = {}


def get_service() -> SmartWaterService:
    if "svc" not in _state:
        _state["svc"] = SmartWaterService(Database(config.DB_PATH))
    return _state["svc"]


@asynccontextmanager
async def lifespan(app: FastAPI):
    get_service()   # load models & reference data once at startup
    yield


# Native OpenTelemetry is disabled: not needed here, and the installed
# opentelemetry-api release is incompatible with FastAPI's logs hook.
app = FastAPI(title="Smart Water Management API", version=__version__, lifespan=lifespan,
              telemetry={"tracing": False, "metrics": False, "logs": False},
              description="Proactive bill/consumption risk detection, complaint routing & incident grouping, "
                          "and usage forecasting. ML recommends; authorised staff approve.")
app.add_middleware(CORSMiddleware, allow_origins=["*"], allow_methods=["*"], allow_headers=["*"])


@app.exception_handler(WorkflowError)
async def workflow_error(_: Request, exc: WorkflowError):
    return JSONResponse(status_code=exc.status, content={"detail": str(exc)})


# --------------------------------------------------------------------------
# Auth (demo API keys -> roles; replace with SSO in production)
# --------------------------------------------------------------------------
class Principal(BaseModel):
    key_name: str
    role: str
    customer_id: str | None = None

    def can(self, perm: str) -> bool:
        return perm in config.ROLE_PERMISSIONS.get(self.role, set())


def principal(x_api_key: str | None = Header(default=None)) -> Principal:
    info = config.API_KEYS.get(x_api_key or "")
    if not info:
        raise HTTPException(401, "Missing or invalid X-API-Key")
    return Principal(key_name=f"{info['role']}:{info.get('customer_id', 'staff')}", **info)


def require(perm: str):
    def dep(p: Principal = Depends(principal)) -> Principal:
        if not p.can(perm):
            raise HTTPException(403, f"Role '{p.role}' is not allowed to {perm}")
        return p
    return dep


def require_customer_access(customer_id: str, p: Principal) -> None:
    if p.can("view_all"):
        return
    if p.role == "customer" and p.customer_id == customer_id:
        return
    raise HTTPException(403, "Customers can only access their own data")


# --------------------------------------------------------------------------
# Schemas
# --------------------------------------------------------------------------
class ReadingIn(BaseModel):
    customer_id: str = Field(examples=["C002"])
    timestamp_ist: str = Field(examples=["2025-11-20 03:00:00"])
    meter_reading_kl: float | None = Field(examples=[4980.123])
    event_id: str | None = Field(default=None, description="Unique id for idempotent replay")


class BillIn(BaseModel):
    bill_id: str = Field(examples=["B9001"])
    customer_id: str = Field(examples=["C001"])
    billing_month: str = Field(examples=["2025-04"])
    draft_created_at_ist: str | None = None
    opening_reading_kl: float
    closing_reading_kl: float
    billed_usage_kl: float
    rate_inr_per_kl: float
    fixed_charge_inr: float
    draft_amount_inr: float


class ComplaintIn(BaseModel):
    complaint_id: str = Field(examples=["Q9001"])
    complaint_text: str = Field(examples=["Download invoice gives an error"])
    customer_id: str | None = None
    created_at_ist: str | None = None
    bill_id: str | None = None


class RiskReview(BaseModel):
    action: Literal["confirm", "request_inspection", "correct", "resolve", "dismiss"]
    reason: str | None = None
    corrected_amount_inr: float | None = None
    notify_customer: bool = False
    message: str | None = None


class IncidentUpdate(BaseModel):
    action: Literal["edit", "confirm", "reject", "start_investigation", "mark_fixed", "verify_fix", "close"]
    reason: str | None = None
    team: str | None = None
    add_tickets: list[str] | None = None
    remove_tickets: list[str] | None = None
    exception_tickets: list[str] | None = None
    notify_customers: bool = False
    message: str | None = None


class IncidentCreate(BaseModel):
    complaint_ids: list[str] = Field(min_length=2, examples=[["Q0101", "Q0102"]])
    reason: str | None = None


class ComplaintUpdate(BaseModel):
    status: Literal["spam", "duplicate", "irrelevant", "open", "closed"] | None = None
    category: Literal["billing", "meter", "supply", "portal", "general"] | None = Field(
        default=None, description="Assign the ticket to this category's team (completes manual triage)")
    reason: str


# --------------------------------------------------------------------------
# Endpoints from the design
# --------------------------------------------------------------------------
@app.post("/readings", tags=["design"], summary="Validate incoming reading; trigger risk checks")
def post_reading(r: ReadingIn, p: Principal = Depends(require("ingest")),
                 svc: SmartWaterService = Depends(get_service)):
    return svc.ingest_reading(r.customer_id, r.timestamp_ist, r.meter_reading_kl, r.event_id, actor=p.key_name)


@app.post("/bills/validate", tags=["design"], summary="Check draft against trusted readings and tariffs")
def post_bill(b: BillIn, dry_run: bool = Query(False, description="Only report the outcome; store nothing"),
              p: Principal = Depends(require("validate_bill")), svc: SmartWaterService = Depends(get_service)):
    return svc.validate_bill(b.model_dump(), actor=p.key_name, dry_run=dry_run)


@app.post("/complaints", tags=["design"], summary="Classify and suggest team / incident")
def post_complaint(c: ComplaintIn, p: Principal = Depends(require("complaint")),
                   svc: SmartWaterService = Depends(get_service)):
    if p.role == "customer":
        c.customer_id = p.customer_id   # customers can only file for themselves
        if c.bill_id and not svc.db.one("SELECT 1 AS ok FROM bills WHERE bill_id=? AND customer_id=?",
                                        (c.bill_id, p.customer_id)):
            raise HTTPException(403, "Customers can only ask about their own bills")
    return svc.submit_complaint(c.complaint_id, c.complaint_text, c.created_at_ist, c.customer_id, c.bill_id,
                                actor=p.key_name)


@app.get("/risks", tags=["design"], summary="Admin review queue with evidence")
def get_risks(status: str | None = None, case_type: str | None = None, customer_id: str | None = None,
              limit: int = Query(200, le=1000), _: Principal = Depends(require("view_all")),
              svc: SmartWaterService = Depends(get_service)):
    return svc.list_risks(status, case_type, customer_id, limit)


@app.patch("/risks/{case_id}", tags=["design"], summary="Authorized review and disposition")
def patch_risk(case_id: int, body: RiskReview, p: Principal = Depends(require("review_risk")),
               svc: SmartWaterService = Depends(get_service)):
    return svc.review_risk(case_id, body.action, p.key_name, body.reason, body.corrected_amount_inr,
                           body.notify_customer, body.message)


@app.get("/forecast/{customer_id}", tags=["design"], summary="Usage forecast and bill estimate")
def get_forecast(customer_id: str, as_of: str | None = None, days: int = Query(7, ge=1, le=31),
                 p: Principal = Depends(principal), svc: SmartWaterService = Depends(get_service)):
    require_customer_access(customer_id, p)
    return svc.forecast(customer_id, as_of, days)


@app.patch("/incidents/{incident_id}", tags=["design"], summary="Authorized incident resolution and linked updates")
def patch_incident(incident_id: str, body: IncidentUpdate, p: Principal = Depends(require("incident")),
                   svc: SmartWaterService = Depends(get_service)):
    return svc.update_incident(incident_id, body.action, p.key_name, body.reason, body.team, body.add_tickets,
                               body.remove_tickets, body.exception_tickets, body.notify_customers, body.message)


# --------------------------------------------------------------------------
# Supporting endpoints (UI and review)
# --------------------------------------------------------------------------
@app.get("/health", tags=["support"])
def health(svc: SmartWaterService = Depends(get_service)):
    return {"status": "ok", "version": __version__, "model_version": config.MODEL_VERSION,
            "forecast_method": svc.forecaster.chosen}


@app.get("/risks/{case_id}", tags=["support"])
def get_risk(case_id: int, _: Principal = Depends(require("view_all")), svc: SmartWaterService = Depends(get_service)):
    return svc.get_risk(case_id)


@app.get("/incidents", tags=["support"])
def get_incidents(status: str | None = None, _: Principal = Depends(require("view_all")),
                  svc: SmartWaterService = Depends(get_service)):
    return svc.list_incidents(status)


@app.post("/incidents", tags=["support"], summary="Group selected tickets into a new (candidate) incident")
def post_incident(body: IncidentCreate, p: Principal = Depends(require("incident")),
                  svc: SmartWaterService = Depends(get_service)):
    return svc.create_incident_from_tickets(body.complaint_ids, p.key_name, body.reason)


@app.get("/incidents/{incident_id}", tags=["support"])
def get_incident(incident_id: str, _: Principal = Depends(require("view_all")),
                 svc: SmartWaterService = Depends(get_service)):
    return svc.get_incident(incident_id)


@app.get("/complaints", tags=["support"])
def get_complaints(category: str | None = None, status: str | None = None, incident_id: str | None = None,
                   limit: int = Query(500, le=2000), _: Principal = Depends(require("view_all")),
                   svc: SmartWaterService = Depends(get_service)):
    return svc.list_complaints(category, status, incident_id, limit)


@app.get("/complaints/{complaint_id}", tags=["support"])
def get_complaint(complaint_id: str, _: Principal = Depends(require("view_all")),
                  svc: SmartWaterService = Depends(get_service)):
    return svc.get_complaint(complaint_id)


@app.patch("/complaints/{complaint_id}", tags=["support"],
           summary="Assign a team (manual triage) and/or close, reopen or mark spam/duplicate/irrelevant, with a reason")
def patch_complaint(complaint_id: str, body: ComplaintUpdate, p: Principal = Depends(require("handle_ticket")),
                    svc: SmartWaterService = Depends(get_service)):
    return svc.update_complaint(complaint_id, body.status, body.reason, p.key_name, body.category)


@app.get("/bills", tags=["support"])
def get_bills(status: str | None = None, _: Principal = Depends(require("view_all")),
              svc: SmartWaterService = Depends(get_service)):
    sql, args = "SELECT bill_id, customer_id, billing_month, decision, error_type, status, case_id, updated_at, " \
                "json_extract(payload, '$.draft_amount_inr') AS amount_inr, " \
                "json_extract(validation, '$.expected_amount_inr') AS expected_amount_inr, " \
                "json_extract(payload, '$.draft_created_at_ist') AS drafted_at FROM bills", ()
    if status:
        sql, args = sql + " WHERE status=?", (status,)
    return svc.db.query(sql + " ORDER BY bill_id", args)


@app.get("/bills/{bill_id}", tags=["support"])
def get_bill(bill_id: str, _: Principal = Depends(require("view_all")), svc: SmartWaterService = Depends(get_service)):
    return svc.get_bill(bill_id)


@app.get("/customers", tags=["support"])
def get_customers(p: Principal = Depends(principal), svc: SmartWaterService = Depends(get_service)):
    rows = svc.customers.to_dict("records")
    return rows if p.can("view_all") else [r for r in rows if r["customer_id"] == p.customer_id]


@app.get("/customers/{customer_id}/summary", tags=["support"], summary="Customer view data")
def get_customer_summary(customer_id: str, as_of: str | None = None, p: Principal = Depends(principal),
                         svc: SmartWaterService = Depends(get_service)):
    require_customer_access(customer_id, p)
    return svc.customer_summary(customer_id, as_of)


@app.get("/customers/{customer_id}/bills", tags=["support"], summary="Customer's issued bills (held drafts show no amount)")
def get_customer_bills(customer_id: str, p: Principal = Depends(principal),
                       svc: SmartWaterService = Depends(get_service)):
    require_customer_access(customer_id, p)
    return svc.customer_bills(customer_id)


@app.get("/customers/{customer_id}/bills/{bill_id}", tags=["support"], summary="One bill with its breakdown and questions")
def get_customer_bill(customer_id: str, bill_id: str, p: Principal = Depends(principal),
                      svc: SmartWaterService = Depends(get_service)):
    require_customer_access(customer_id, p)
    return svc.customer_bill(customer_id, bill_id)


@app.get("/customers/{customer_id}/complaints", tags=["support"], summary="Customer's own requests and their status")
def get_customer_complaints(customer_id: str, p: Principal = Depends(principal),
                            svc: SmartWaterService = Depends(get_service)):
    require_customer_access(customer_id, p)
    return svc.customer_complaints(customer_id)


@app.get("/dashboard", tags=["support"])
def get_dashboard(_: Principal = Depends(require("view_all")), svc: SmartWaterService = Depends(get_service)):
    return svc.dashboard()


@app.get("/notifications", tags=["support"])
def get_notifications(_: Principal = Depends(require("view_all")), svc: SmartWaterService = Depends(get_service)):
    return svc.db.query("SELECT * FROM notifications ORDER BY id DESC LIMIT 500")


@app.get("/audit", tags=["support"])
def get_audit(limit: int = Query(200, le=2000), _: Principal = Depends(require("view_all")),
              svc: SmartWaterService = Depends(get_service)):
    return svc.db.query("SELECT * FROM audit_log ORDER BY id DESC LIMIT ?", (limit,))


@app.get("/model-metrics", tags=["support"], summary="Offline evaluation results from training")
def get_metrics(_: Principal = Depends(require("view_all"))):
    path = config.REPORTS_DIR / "metrics.json"
    if not path.exists():
        raise HTTPException(404, "Run `python -m smart_water.train` first")
    m = json.loads(path.read_text())
    m.pop("eda", None)
    return m


@app.get("/whoami", tags=["support"])
def whoami(p: Principal = Depends(principal)):
    return p


# --------------------------------------------------------------------------
# SAP UI5 web app (served statically)
# --------------------------------------------------------------------------
if config.WEBAPP_DIR.exists():
    app.mount("/ui", StaticFiles(directory=config.WEBAPP_DIR, html=True), name="ui")


@app.get("/", include_in_schema=False)
def root():
    return RedirectResponse("/ui/")
