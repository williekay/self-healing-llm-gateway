# Changelog

All notable changes to this project are recorded here. Dates are the day the
change landed in this repo.

## Unreleased

- Service layer (`service.py`): request validation (`validation.py`),
  per-client token-bucket rate limiting (`ratelimit.py`), optional env API
  key, SQLite request audit (`storage.py`), typed errors, structured
  JSON logging.
- New endpoints: `GET /v1/models`, `GET /providers`, `GET /ready`,
  `GET /history` (filterable, paginated). Validation/rate-limit failures
  now return typed 400/429 responses before any provider is touched.
- CLI subcommands (`serve`, `history`, `models`); no-arg run still serves.
- Dockerfile, docker-compose, Makefile, `.env.example`, architecture/API docs.

## 0.1.0

- Initial release: core engine, CLI, demo, tests and CI.
