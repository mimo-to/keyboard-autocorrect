PYTHON := $(if $(wildcard .venv/bin/python),.venv/bin/python,python3)

.PHONY: check test verify

check: test
	$(PYTHON) -m compileall -q corrector tests

test:
	$(PYTHON) -m unittest discover -s tests -v

verify:
	printf 'Please save the file before closing the terminal window.\n' | $(PYTHON) -m corrector.pipeline | grep -Fx 'Please save the file before closing the terminal window.'
