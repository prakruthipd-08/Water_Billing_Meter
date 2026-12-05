import warnings

import pytest

from smart_water import config

warnings.filterwarnings("ignore", category=DeprecationWarning)


@pytest.fixture(scope="session", autouse=True)
def trained_models():
    """Models are produced by the training pipeline; train once if missing."""
    needed = ["consumption_detector.joblib", "complaint_model.joblib", "forecaster.joblib"]
    if not all((config.MODELS_DIR / n).exists() for n in needed):
        from smart_water import train
        train.main(skip_eda=True)


@pytest.fixture()
def service():
    from smart_water.db import Database
    from smart_water.services import SmartWaterService
    return SmartWaterService(Database(":memory:"))


@pytest.fixture()
def client(service):
    from fastapi.testclient import TestClient

    from smart_water import api
    api._state["svc"] = service
    with TestClient(api.app) as c:
        yield c
    api._state.pop("svc", None)


ADMIN = {"X-API-Key": "admin-demo-key"}
BILLING = {"X-API-Key": "billing-demo-key"}
SUPPORT = {"X-API-Key": "support-demo-key"}
C001 = {"X-API-Key": "customer-c001-key"}
