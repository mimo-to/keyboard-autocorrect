.PHONY: check test verify

check: test
	python3 -m compileall -q corrector tests

test:
	python3 -m unittest discover -s tests -v

verify:
	printf 'Please save the file before closing the terminal window.\n' | python3 -m corrector.pipeline | grep -Fx 'Please save the file before closing the terminal window.'
