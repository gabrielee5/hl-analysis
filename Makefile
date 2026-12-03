.PHONY: dev api web build replay record test lint

dev:            ## backend (live, :8000) + Vite UI with hot reload (:5173)
	@$(MAKE) -j2 api web

api:
	uv run python -m hlflow

web:
	cd web && npm run dev

build:          ## build the UI into web/dist; the backend then serves it on :8000
	cd web && npm run build

record:         ## live + save raw payloads to fixtures/rec_<utc>/
	uv run python -m hlflow --record

replay:         ## offline replay of the bundled recording, UI on :5174
	@$(MAKE) -j2 replay-api replay-web

replay-api:
	uv run python -m hlflow --replay fixtures/ws/public_20261203T132526Z.jsonl --port 8001

replay-web:
	cd web && HLFLOW_API=http://127.0.0.1:8001 npx vite --port 5174

test:
	uv run pytest -q
	cd web && npx tsc --noEmit -p .

lint:
	uv run ruff check src tests
