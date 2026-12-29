# Self-Healing LLM Gateway

I built this because an app that depends on one AI provider goes down when that
provider does. This gateway sits in front of two providers. It sends each
request to the primary first. If the primary times out, errors, or stops
responding, the gateway retries, then fails over to the backup automatically,
so the customer still gets an answer. When the primary recovers, a circuit
breaker probe detects it and traffic moves back on its own.

Python 3.11+, standard library only. No dependencies to install.

## Architecture

```
                +----------------------+
  client  ----> |  Gateway             |
  POST          |  - per-provider      |
  /v1/chat/     |    timeout + retries |
  completions   |  - circuit breakers  |
                |  - metrics + logs    |
                +----+------------+----+
                     |            |
              try first     fail over
                     |            |
                +----v----+  +----v----+
                | primary |  | backup  |
                | provider|  | provider|
                +---------+  +---------+
```

Each provider is either a controllable mock (for the demo and tests) or a real
OpenAI-compatible HTTP endpoint configured by environment variables.

## How the self-healing works

Every provider has its own circuit breaker with three states:

- **Closed** (normal): requests flow through. Consecutive retryable failures
  are counted; a success resets the count.
- **Open**: after the failure threshold is hit, requests skip that provider
  immediately instead of waiting on a dead endpoint, and go straight to the
  next provider in the chain.
- **Half-open**: after a cooldown, one probe request is allowed through. If it
  succeeds, the breaker closes and normal traffic resumes. If it fails, the
  breaker re-opens for another cooldown.

Failover triggers on timeouts, connection errors, HTTP 408, 429, and 5xx.
Other 4xx responses do **not** fail over: they mean the request itself is bad,
so sending it to the backup would just repeat the mistake. Those are returned
to the client as-is and do not count against the breaker.

Every response says who served it, in the `X-Gateway-Provider` and
`X-Gateway-Failover` headers and in a `gateway` field in the body with the
full attempt trail. Failover events are logged as structured JSON lines.

## Quickstart

Run the demo (no install needed):

```bash
python scripts/demo.py
```

Run the gateway with mock providers:

```bash
PYTHONPATH=src python -m self_healing_llm_gateway
# listening on http://127.0.0.1:8080
```

Send a request:

```bash
curl -X POST localhost:8080/v1/chat/completions \
  -H 'Content-Type: application/json' \
  -d '{"model":"auto","messages":[{"role":"user","content":"hello"}]}'
```

Kill the primary live, then send the same request again and watch the backup
answer:

```bash
curl -X POST localhost:8080/control/providers/primary \
  -H 'Content-Type: application/json' -d '{"mode":"down"}'
curl localhost:8080/health
curl localhost:8080/metrics
```

Mock modes are `healthy`, `slow`, `down`, and `bad_request`. Revive with
`{"mode":"healthy"}`; after the cooldown the half-open probe closes the
breaker and traffic returns to the primary.

Run the tests:

```bash
PYTHONPATH=src python -m unittest discover -s tests -v
```

## Demo walkthrough

`python scripts/demo.py` starts the gateway with primary and backup mocks,
sends 5 requests, kills the primary mid-demo through the control endpoint,
sends 5 more, revives the primary, and shows the probe bringing traffic back.
Real output from my run (latencies vary by machine; the first request carries
warm-up cost):

```
Phase 1: primary healthy
  request 1: HTTP 200, served by primary, 79 ms
  ...
Phase 2: primary down, customers keep asking
  request 1: HTTP 200, served by backup (failover), 69 ms
  ...
  health: degraded, primary breaker open after 2 consecutive failures
Phase 3: half-open probe, traffic returns to primary
  request 1: HTTP 200, served by primary, 32 ms
  ...
  health: ok, primary breaker closed

Timeline summary
  Before (primary): 5/5 HTTP 200, avg 46 ms, p95 79 ms
  During (backup) : 5/5 HTTP 200, avg 52 ms, p95 69 ms
  After  (primary): 3/3 HTTP 200, avg 32 ms, p95 32 ms
  Total: 13/13 succeeded (100%), 5 failovers, primary failures 2, backup successes 5
```

13 of 13 requests succeeded across the outage. The first request after the
kill paid for two failed primary attempts; once the breaker opened, the rest
skipped the dead primary entirely.

## API

| Endpoint | Description |
|---|---|
| `POST /v1/chat/completions` | OpenAI-shaped request/response subset (`model`, `messages`, optional `temperature`, `max_tokens`). Response adds a `gateway` field: provider, failover flag, latency, attempts. |
| `GET /health` | `ok`, `degraded` (primary breaker not closed but a backup is up), or `down`, plus per-provider breaker state. |
| `GET /metrics` | Request totals, success rate, failover count, per-provider attempts/successes/failures, and latency avg/p50/p95/p99 computed from recorded samples. |
| `POST /control/providers/{name}` | Set a mock provider's mode. Demo/test tool; disable it outside local use. |

## Configuration

Everything is environment variables. API keys are never in code or config:
you give the gateway the *name* of the variable holding the key.

| Variable | Default | Meaning |
|---|---|---|
| `GATEWAY_HOST` / `GATEWAY_PORT` | `127.0.0.1` / `8080` | Listen address |
| `PROVIDER_TIMEOUT_SECONDS` | `2.0` | Per-attempt timeout |
| `PROVIDER_MAX_ATTEMPTS` | `2` | Attempts per provider before failing over |
| `RETRY_BACKOFF_SECONDS` | `0.05` | Base backoff between attempts (multiplied by attempt number) |
| `CIRCUIT_FAILURE_THRESHOLD` | `3` | Consecutive failures that open the breaker |
| `CIRCUIT_COOLDOWN_SECONDS` | `5.0` | Time open before the half-open probe |
| `GATEWAY_CONTROL_ENABLED` | `true` | Enable the mock control endpoint |
| `PRIMARY_TYPE` / `BACKUP_TYPE` | `mock` | `mock` or `openai` |
| `PRIMARY_NAME` / `BACKUP_NAME` | `primary` / `backup` | Provider name in responses and metrics |
| `PRIMARY_MOCK_LATENCY_MS` / `BACKUP_MOCK_LATENCY_MS` | `30` / `45` | Mock response delay |
| `PRIMARY_MOCK_MODE` / `BACKUP_MOCK_MODE` | `healthy` | Starting mock mode |
| `PRIMARY_BASE_URL` / `BACKUP_BASE_URL` | - | Required for `openai`: e.g. `https://api.openai.com/v1` |
| `PRIMARY_MODEL` / `BACKUP_MODEL` | - | Required for `openai`: model sent upstream |
| `PRIMARY_API_KEY_ENV` / `BACKUP_API_KEY_ENV` | - | Name of the env var holding the API key |

Example with two real providers:

```bash
export OPENAI_API_KEY=...        # your key, in your shell only
export BACKUP_API_KEY=...
PRIMARY_TYPE=openai PRIMARY_BASE_URL=https://api.openai.com/v1 \
  PRIMARY_MODEL=gpt-4o-mini PRIMARY_API_KEY_ENV=OPENAI_API_KEY \
BACKUP_TYPE=openai BACKUP_BASE_URL=https://your-backup.example/v1 \
  BACKUP_MODEL=your-backup-model BACKUP_API_KEY_ENV=BACKUP_API_KEY \
GATEWAY_CONTROL_ENABLED=false \
PYTHONPATH=src python -m self_healing_llm_gateway
```

## Design decisions

- **Standard library only.** `http.server` and `urllib` are enough for this,
  and zero dependencies means the demo runs anywhere Python 3.11+ does.
- **Timeout enforced outside the provider call.** Each call runs in a daemon
  thread joined with the timeout, so a hung provider is abandoned instead of
  blocking the request. The abandoned thread finishes on its own; for the
  HTTP provider, `urllib` also gets the same timeout.
- **4xx does not fail over.** A malformed request fails the same way on every
  provider. Only signs of a sick provider (timeout, connection error, 408,
  429, 5xx) trigger retries, failover, and breaker counting.
- **One probe in half-open.** Letting a flood through the moment the cooldown
  ends would re-kill a recovering provider and make the breaker flap.
- **The attempt trail is in the response.** When something fails over at 3am,
  I want the evidence in the response and the logs, not a guess.

## Limitations

Honest list:

- Single process. Breaker state and metrics are in memory, so they reset on
  restart and are not shared across replicas.
- No streaming responses; completions are request/response only.
- Two providers in the chain (primary + backup), fixed by the config loader.
  The gateway core itself accepts any list.
- Authentication is one optional shared API key (`GATEWAY_API_KEY`) plus
  per-client rate limiting. That is a floor, not a product: put it behind
  your own auth or on a private network for anything real, and disable the
  control endpoint (`GATEWAY_CONTROL_ENABLED=false`) outside local demos.
- Latency samples are kept for the life of the process, unbounded. Fine for a
  demo; a long-running deployment would want a rolling window.
- Mock token usage is a word count estimate, not a real tokenizer.

## Roadmap

- Streaming (SSE) with failover before the first token.
- N-provider chains from config, with weighted or latency-based selection.
- Rolling-window metrics and a Prometheus exposition format.
- Shared breaker state (Redis) for multi-replica deployments.
- Per-client API keys with quotas (today: one optional shared key +
  per-client rate limiting).

## License

MIT. See [LICENSE](LICENSE).

## Service layer, API and history (deepened 2026-12-29)

I deepened this from a core-plus-CLI project into a layered service,
without changing the core behaviour above:

```mermaid
flowchart TD
    CLI[CLI] --> SVC[service.py]
    API[api.py HTTP JSON] --> SVC
    SVC --> CORE[core engine]
    SVC --> DB[(SQLite history)]
```

Quickstart:

```bash
make test                                   # 44 tests
PYTHONPATH=src python3 -m self_healing_llm_gateway serve --port 8080
curl -s localhost:8080/health
docker compose up --build                   # non-root, healthchecked
```

Docker build and run verified Dec 29, 2026: image `williekay/self-healing-llm-gateway:local` built from this Dockerfile and the container health endpoint returned 200.

Endpoints: `POST /v1/chat/completions`, `GET /health`, `GET /ready`, `GET /metrics`, `GET /v1/models`, `GET /providers`, and more
in [docs/api.md](docs/api.md). Architecture notes:
[docs/architecture.md](docs/architecture.md). Config is env/JSON
(`GATEWAY_*`, see `.env.example`); logs are structured JSON;
errors are typed with stable codes.

Real output from my re-run:

```text
primary [primary] Answer to: hello
failover: backup True
models: ['auto', 'mock-primary', 'mock-backup']   audited requests: 2
```

Measured: Re-ran 2026-12-29: demo 13/13 requests succeeded across a killed primary (5 failovers); service-layer check above used the in-repo mock providers (synthetic, no network, no keys). Latencies vary by machine and I am not quoting them as a benchmark.

Design decisions and tradeoffs: Validation and rate limiting run before any provider is touched, so garbage requests never trip a breaker. The audit trail stores a 120-char prompt preview, provider, failover flag and latency, not full prompts, because an audit log that hoards user text is a liability. Rate limiting is per API key when present, else per IP; buckets are in-process, which is correct for one replica and documented as such. Auth is a single optional shared key from the environment; per-client keys are roadmap, not a claim.

Honest limitations: No streaming; two providers from config (core accepts a list); in-process rate-limit/breaker state (single replica); latency samples unbounded; mock usage is a word-count estimate.

Roadmap:

- Streaming (SSE) with failover before first token
- N-provider config with weighted selection
- Per-client API keys with quotas
- Prometheus metrics + rolling windows
- Shared state for multi-replica deploys
