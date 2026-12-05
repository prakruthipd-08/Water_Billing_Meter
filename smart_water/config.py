"""Central configuration: paths, splits, thresholds, routing and demo auth.

Every value can be overridden with an environment variable where noted, so the
same code runs in tests, demos and a pilot without edits.
"""

from __future__ import annotations

import os
from pathlib import Path
# test line

ROOT = Path(__file__).resolve().parent.parent
DATA_DIR = Path(os.environ.get("SW_DATA_DIR", ROOT / "Smart_Water_Data_V2"))
MODELS_DIR = Path(os.environ.get("SW_MODELS_DIR", ROOT / "models"))
REPORTS_DIR = Path(os.environ.get("SW_REPORTS_DIR", ROOT / "reports"))
FIGURES_DIR = REPORTS_DIR / "figures"
DB_PATH = Path(os.environ.get("SW_DB_PATH", ROOT / "smart_water.db"))
WEBAPP_DIR = ROOT / "webapp"

MODEL_VERSION = "2025.12-v1"
TIMEZONE = "Asia/Kolkata"  # all timestamps in the files are IST wall-clock

# Chronological splits (design section 6, reused for anomaly detection).
TRAIN_END = "2025-08-31 23:59:59"
VALID_END = "2025-10-31 23:59:59"
# Complaint classifier: time split; the Nov-12 incident lands in test.
COMPLAINT_TRAIN_END = "2025-09-30 23:59:59"

# --- Billing validation -----------------------------------------------------
AMOUNT_TOLERANCE_INR = 1.0        # rounding tolerance on the bill amount
USAGE_TOLERANCE_KL = 0.01         # tolerance on usage / boundary readings
UNUSUAL_USAGE_ROBUST_Z = 3.5      # statistical check for valid-but-unusual bills

# --- Complaint routing ------------------------------------------------------
CATEGORY_TO_TEAM = {
    "billing": "Billing",
    "meter": "Meter operations",
    "supply": "Field operations",
    "portal": "IT support",
    "general": "Customer support",
}
MIN_CONFIDENCE = float(os.environ.get("SW_MIN_CONFIDENCE", 0.60))
URGENT_KEYWORDS = (
    "burst", "flood", "flooding", "contaminat", "sewage", "emergency",
    "unsafe", "dirty water", "no water", "supply stopped",
)
# Incident grouping (similarity threshold is tuned and saved by training).
GROUP_WINDOW_HOURS = float(os.environ.get("SW_GROUP_WINDOW_HOURS", 24))
GROUP_MIN_SIZE = int(os.environ.get("SW_GROUP_MIN_SIZE", 5))
DEFAULT_SIMILARITY_THRESHOLD = 0.5
SERVICE_MATCH_SIMILARITY = 0.6  # similarity credited to a shared affected service

# --- Consumption risk -------------------------------------------------------
ALERT_MERGE_GAP_HOURS = 6         # consecutive meter alerts merge into one case
SUSTAINED_MIN_HOURS = 6           # sustained-elevation rule window

# --- Demo authentication (replace with SSO / OAuth in production) -----------
# X-API-Key -> role. Customer keys are scoped to a single customer_id.
API_KEYS: dict[str, dict] = {
    "admin-demo-key": {"role": "admin"},
    "billing-demo-key": {"role": "billing"},
    "support-demo-key": {"role": "support"},
}
for _i in range(1, 13):
    _cid = f"C{_i:03d}"
    API_KEYS[f"customer-{_cid.lower()}-key"] = {"role": "customer", "customer_id": _cid}

ROLE_PERMISSIONS = {
    "admin": {"ingest", "validate_bill", "complaint", "review_risk", "incident", "handle_ticket", "view_all"},
    "billing": {"validate_bill", "review_risk", "handle_ticket", "view_all"},   # answers bill questions
    "support": {"complaint", "incident", "review_risk", "handle_ticket", "view_all"},
    "customer": {"complaint", "view_own"},
}
