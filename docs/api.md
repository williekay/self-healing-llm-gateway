# API: Self-Healing LLM Gateway

Base URL when serving locally: `http://127.0.0.1:8080`.
JSON in, JSON out. Errors are `{"error": {"code": "...", "message": "..."}}`
with the status from the typed error (400 validation, 404 not found,
409 conflict, 429 rate limited where applicable).

## Endpoints

- `POST /v1/chat/completions`
- `GET /health`
- `GET /ready`
- `GET /metrics`
- `GET /v1/models`
- `GET /providers`
- `GET /history?status=&q=&limit=&offset=`
- `POST /control/providers/{name}`

## Pagination

List endpoints accept `limit`/`offset` and return
`{"items": [...], "total": N, "limit": L, "offset": O, "has_more": bool}`.
Filters are query parameters documented per endpoint above.

## Example (real output, re-run 2026-12-29)

```text
primary [primary] Answer to: hello
failover: backup True
models: ['auto', 'mock-primary', 'mock-backup']   audited requests: 2
```

## Run it

```bash
PYTHONPATH=src python3 -m self_healing_llm_gateway serve --port 8080
# or: make serve   /   docker compose up --build
```
