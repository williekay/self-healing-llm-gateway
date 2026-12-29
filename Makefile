.PHONY: test demo serve docker-build docker-up lint
PYTHON ?= python3
export PYTHONPATH := src

test:
	$(PYTHON) -m unittest discover -s tests -v

demo:
	python3 scripts/demo.py

serve:
	$(PYTHON) -m self_healing_llm_gateway serve

lint:
	$(PYTHON) -m compileall -q src tests scripts

docker-build:
	docker build -t self-healing-llm-gateway .

docker-up:
	docker compose up --build
