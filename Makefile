.PHONY: run web web-start web-stop web-restart web-status install

run:
	./run.sh

web:
	./run-web.sh

web-start:
	./run-web.sh start

web-stop:
	./run-web.sh stop

web-restart:
	./run-web.sh restart

web-status:
	./run-web.sh status

install:
	.venv/bin/pip install -e .
