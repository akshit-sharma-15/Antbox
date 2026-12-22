PYTHON ?= python
DATA ?= labels/dev

.PHONY: install db-up load-data test eval run

install:
	pip install -r requirements.txt -r requirements-dev.txt

db-up:
	docker compose up -d postgres

load-data:
	$(PYTHON) -m app.ingest

test:
	pytest -q

eval:
	$(PYTHON) -m evals.run_eval --data $(DATA)

run:
	uvicorn app.main:app --host 0.0.0.0 --port 8000
