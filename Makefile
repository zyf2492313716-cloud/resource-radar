.PHONY: test smoke

test:
	python3 -m unittest discover -s tests -v

smoke:
	python3 tests/smoke_live.py
