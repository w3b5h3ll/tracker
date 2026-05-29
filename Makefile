.PHONY: run web install

run:
	./run.sh

web:
	./run-web.sh

install:
	.venv/bin/pip install -e .
