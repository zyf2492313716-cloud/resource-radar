.PHONY: test smoke docker-up docker-down

test:
	python3 -m unittest discover -s tests -v

smoke:
	python3 tests/smoke_live.py

docker-up:
	docker compose up -d --build

docker-down:
	docker compose down
