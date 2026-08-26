.PHONY: start stop destroy status run test

## start: launch Temporal dev server, Ollama, and the worker (idempotent)
start:
	./scripts/start.sh

## stop: stop the processes started by `make start`
stop:
	./scripts/stop.sh

## destroy: stop everything and delete local state (workflow history!)
destroy:
	./scripts/destroy.sh

## status: show what's running
status:
	./scripts/status.sh

## run: start a research workflow (QUESTION="..." to override)
run:
	.venv/bin/python -m poc.starter $(if $(QUESTION),"$(QUESTION)",)

## test: run the end-to-end tests (no Ollama needed — it's stubbed)
test:
	.venv/bin/python -m pytest tests/ -v
