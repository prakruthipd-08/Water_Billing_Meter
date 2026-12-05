PY ?= .venv/bin/python
PORT ?= 8811

.PHONY: setup train test replay replay-demo serve ui-test all clean

setup:            ## create venv (Python 3.12) and install pinned dependencies
	python3.12 -m venv .venv
	.venv/bin/pip install --upgrade pip
	.venv/bin/pip install -r requirements.txt

train:            ## EDA + train/evaluate all models -> models/, reports/
	$(PY) -m smart_water.train

test:             ## unit + API tests
	$(PY) -m pytest -q

replay:           ## replay CSVs through the API into smart_water.db; leaves all alerts/incidents for you to review
	$(PY) -m smart_water.replay

replay-demo:      ## same, then also runs example staff decisions (corrects a bill, closes the incident)
	$(PY) -m smart_water.replay --demo-workflow

serve:            ## API + SAP UI5 app on http://127.0.0.1:$(PORT)/ui/
	.venv/bin/uvicorn smart_water.api:app --port $(PORT)

ui-test:          ## headless-Chrome end-to-end UI test (server must be running; changes the demo DB)
	node scripts/ui_smoke_test.mjs http://127.0.0.1:$(PORT)

all: train test replay

clean:
	rm -f smart_water.db smart_water.db-shm smart_water.db-wal
	rm -rf models/*.joblib reports/metrics.json reports/bill_validation.csv reports/figures/*.png
