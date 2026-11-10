<p align="center">
  <img src="docs/images/banner.png" alt="Larawag banner" width="100%">
</p>

# Larawag

**Every signal, once.**

## What it is

Larawag is a guarded intake API for support messages. Each message is turned into exactly one
classified ticket, no matter how many times it is retried: every request is **idempotent**,
**traced**, **signed** and **tested**. Python (FastAPI + PostgreSQL) in a hexagonal architecture,
with n8n alongside in the same Docker Compose stack.

## The problem

![A retry is not a new request](docs/images/01-problem.png)

A caller that times out retries, even though the first request may still be running.
Without protection, both attempts are processed and the same message becomes two tickets.
Larawag lets the database decide which attempt does the work; every other attempt gets the same result or a clear "still processing".

## Four pillars

![Idempotent, Traced, Signed, Tested](docs/images/02-pillars.png)

- **Idempotent.** Every request has an `Idempotency-Key` (or, without one, the SHA-256 of the raw
  body). One atomic `INSERT ... ON CONFLICT (key) DO UPDATE ... WHERE ... RETURNING key` claims the
  key with a **2-minute lease**: only the caller that gets a row back does the work. A failed key or
  an expired lease can be claimed again; a finished key replays its stored result. A `UNIQUE`
  constraint on `tickets.idempotency_key` is the second line of defense.
- **Traced.** Every attempt gets its own `trace_id` (the caller's `X-Trace-Id` if it is a valid UUID,
  otherwise a new one), returned in the `X-Trace-Id` response header. Each step is written to the
  `events` table with metadata only (never the message text), and `GET /events` reads it back by
  `trace_id` or `idempotency_key`. An `X-N8N-Execution-Id` header is stored on every event.
- **Signed.** HMAC-SHA256 over the timestamp, method, path with query, `Idempotency-Key` and raw body,
  compared in constant time. Timestamps more than **5 minutes** (300 s) from the server clock are
  rejected. Bodies over **64 KB** get `413` before the signature is even checked. The API connects
  to Postgres as a **least-privilege role** that can only read and write rows in its four tables.
- **Tested.** Unit tests run the use case and HTTP layer against in-memory fakes; integration tests
  run against the real Postgres; the concurrency and injection suites hit the running API over
  real HTTP.

## How a message flows

![How a message flows](docs/images/03-flow.png)

> The n8n half of the picture (webhook, validation, retries) and the LLM classifier are on the
> [roadmap](#roadmap). Today any client that signs its requests plays the channel's role, such as
> [`tools/send_message.py`](tools/send_message.py), and a keyword `RuleClassifier` sits behind the
> classifier port.

```mermaid
sequenceDiagram
    participant C as Client
    participant A as API (middleware + route)
    participant U as IntakeMessage
    participant K as idempotency_keys
    participant R as RuleClassifier
    participant T as tickets
    participant E as events

    C->>A: POST /messages with X-Timestamp, X-Signature, Idempotency-Key
    A->>A: trace_id from X-Trace-Id or a new UUID
    break body over 64 KB
        A-->>C: 413 request body too large
    end
    break bad signature or timestamp outside 5 minutes
        A-->>C: 401 unauthorized
    end
    break body fails validation
        A-->>C: 422 field locations and messages only
    end
    A->>U: execute(message)
    U->>K: INSERT ... ON CONFLICT claim with 2-minute lease
    alt claimed: new key, failed key or expired lease
        U->>E: claimed / ok
        U->>R: classify(text)
        U->>E: classified / ok, category
        U->>T: INSERT ticket
        U->>K: complete: status done, store result
        U->>E: ticket_created / ok, ticket_id
        A-->>C: 200 ticket_id, category, urgent, needs_review
    else claimed, but classify or insert raises
        U->>K: fail: key can be claimed again
        U->>E: failed / error, exception type
        A-->>C: 500 internal error
    else done: duplicate
        U->>E: duplicate / ok
        A-->>C: 200 stored result, same ticket
    else in progress: lease still held
        U->>E: duplicate_in_progress / rejected
        A-->>C: 409 already processing
    end
```

## What the tests prove

![What the tests prove](docs/images/04-proof.png)

[`test_concurrency_http.py`](backend/tests/integration/test_concurrency_http.py) and
[`test_injection_http.py`](backend/tests/integration/test_injection_http.py) send correctly signed
requests to the running API, so the whole path is exercised: middleware, thread pool, connection pool and Postgres.

- **50 identical requests released at once** by one barrier: only `200` and `409` come back, every `200` has the same `ticket_id`, and exactly one row is in `tickets`.
- **50 different keys at once** all get `200` and 50 distinct tickets, and a **byte-for-byte replay** of a captured request returns the original ticket without a new row.
- **8 SQL injection payloads** in `text`, `user_id`, `Idempotency-Key` and the `/events` query are stored and matched as plain data: all four tables and a canary ticket survive, and a payload as `trace_id` gets `422` before any SQL runs.
- **5 prompt-injection texts** (English and Spanish) still produce one of the four categories (`billing`, `bug`, `account`, `other`) with boolean flags and nothing else.
- **No `422` echoes the input**: invalid bodies, malformed JSON and bad `/events` queries carrying a random marker never return it.

The tests run inside the `api` container (dev stage only; the image doesn't include them):

```powershell
docker compose exec api pytest
docker compose exec api pytest -m "concurrency or security"
```

## Traceability

![One action, every attempt](docs/images/05-trace.png)

Send the same message twice with the same key, then ask for its events
(see [Run it](#run-it) for setting `HMAC_SECRET`):

```powershell
python tools/send_message.py --text "urgent: I was charged twice on my invoice" --user-id u-1 --key demo-1
python tools/send_message.py --text "urgent: I was charged twice on my invoice" --user-id u-1 --key demo-1
python tools/send_message.py --events --key demo-1
```

That last command sends a signed `GET /events?idempotency_key=demo-1` and returns the events oldest
first. Shortened (`idempotency_key`, `n8n_execution_id` and `created_at` are on every event too):

```json
[
  { "trace_id": "ce49687d-…", "step": "claimed",        "status": "ok", "detail": null },
  { "trace_id": "ce49687d-…", "step": "classified",     "status": "ok", "detail": { "category": "billing" } },
  { "trace_id": "ce49687d-…", "step": "ticket_created", "status": "ok", "detail": { "ticket_id": 476 } },
  { "trace_id": "9db5ef9d-…", "step": "duplicate",      "status": "ok", "detail": null }
]
```

- **Attempt 1** (`ce49687d-…`) did the work: `claimed`, `classified` with the category, `ticket_created` with the ticket id.
- **Attempt 2** (`9db5ef9d-…`) has its own `trace_id` and a single `duplicate` event: it got the stored result, and no new ticket was created.
- An attempt that arrives while the first one still holds the lease shows `duplicate_in_progress` / `rejected` (and got `409`); a run that crashed shows `failed` / `error` with only the exception type.

`GET /events?trace_id=<uuid>` returns just one attempt. `detail` is limited to an allow-list
(`category`, `ticket_id`, `error`) and the message text is never stored in `events`.

## Architecture

Hexagonal (Ports & Adapters): the domain and the use case know nothing about HTTP, SQL or LLMs.

```text
backend/
├── app/
│   ├── domain/                    # pure Python, no framework imports
│   │   ├── models.py              #   IncomingMessage, Classification, Ticket, Category
│   │   └── errors.py              #   AlreadyProcessing
│   ├── application/
│   │   ├── ports.py               #   IdempotencyStore, TicketRepository, Classifier, EventLog, EventReader
│   │   └── intake.py              #   IntakeMessage: the use case
│   ├── adapters/
│   │   ├── inbound/               # the outside world calling in
│   │   │   ├── http.py            #   POST /messages, GET /events
│   │   │   ├── signature.py       #   HMAC check and body size limit
│   │   │   ├── tracing.py         #   trace_id per request
│   │   │   └── security_headers.py
│   │   └── outbound/              # the app calling out
│   │       ├── db.py              #   shared connection pool
│   │       ├── postgres_idempotency.py
│   │       ├── postgres_tickets.py
│   │       ├── postgres_events.py
│   │       └── rule_classifier.py
│   ├── config.py                  # settings from the environment, secrets as SecretStr
│   └── main.py                    # composition root
└── tests/
    ├── fakes.py                   # in-memory implementations of the ports
    ├── unit/
    └── integration/
db/init/                           # schema and least-privilege role, run on first start
tools/send_message.py              # demo client
```

| Pattern | Where |
|---|---|
| Ports & Adapters | `application/ports.py` declares `Protocol`s; inbound and outbound adapters implement them structurally |
| Adapter | `postgres_*.py` adapt psycopg to the ports; `http.py` adapts FastAPI to the use case |
| Repository | `PostgresTicketRepository` behind `TicketRepository` |
| Strategy | `RuleClassifier` behind `Classifier`, replaceable without touching the use case |
| Composition Root | `main.py`: `build_intake()` wires the adapters into `IntakeMessage` |
| Fakes in tests | `tests/fakes.py`: `InMemoryIdempotencyStore` (mirrors the claim SQL), `InMemoryTicketRepository`, `FakeClassifier`, `ListEventLog` |

## Run it

Requirements: Docker with Compose, and Python 3.10+ for the demo client. Commands are for PowerShell,
from the repository root.

**1. Create `.env`** (first time only: `Copy-Item` overwrites an existing `.env`):

```powershell
Copy-Item .env.example .env
```

Generate a value for each secret (`POSTGRES_PASSWORD`, `APP_DB_PASSWORD`, `N8N_ENCRYPTION_KEY`,
`HMAC_SECRET`) by running this once per secret and pasting the output into `.env`:

```powershell
python -c "import secrets; print(secrets.token_urlsafe(32))"
```

The output is URL-safe, which matters because both database passwords end up inside `DATABASE_URL`.
The database passwords are applied only when the `postgres_data` volume is first created.

**2. Start the stack** (waits until every service is healthy):

```powershell
docker compose up -d --build --wait
```

- API: http://127.0.0.1:8000/health
- n8n: http://127.0.0.1:5678

Postgres has **no published port, on purpose**: only the containers on the Compose network can reach
it. For a shell, use `docker compose exec postgres psql -U <POSTGRES_USER> -d larawag`.

That command runs the dev stage (`compose.override.yaml`: hot reload, tests mounted). For prod, set
`STAGE=prod` in `.env` and run `docker compose -f compose.yaml up -d --build --wait`.

**3. Run the tests:**

```powershell
docker compose exec api pytest
```

**4. Send a signed message** with the demo client ([`tools/send_message.py`](tools/send_message.py),
standard library only). It reads `HMAC_SECRET` from the environment; this loads it from `.env` into
the current PowerShell session:

```powershell
$env:HMAC_SECRET = (Select-String -Path .env -Pattern '^HMAC_SECRET=(.*)$').Matches[0].Groups[1].Value
python tools/send_message.py --text "I can't log in to my account" --user-id u-1 --key demo-2
python tools/send_message.py --events --key demo-2
```

It prints the HTTP status, the `X-Trace-Id` and the JSON response, and exits with `1` on any status
outside 2xx. `--url` points it at another base URL (default `http://127.0.0.1:8000`).

## Security

What is in place, and what is still missing, is in [SECURITY.md](SECURITY.md).

`POST /messages` and `GET /events` require `X-Timestamp` (Unix seconds) and
`X-Signature: hex(HMAC-SHA256(HMAC_SECRET, signed_payload))`, where:

```text
signed_payload = "<X-Timestamp>\n<METHOD>\n<path_with_query>\n<Idempotency-Key or empty>\n" + raw body
```

`METHOD` is upper case, `path_with_query` is exactly what goes on the wire (percent-encoding
included), the key line is empty when the header is absent, and `GET` signs an empty body.
Every signature failure (missing header, bad timestamp, wrong signature) gets the same
`401 {"detail": "unauthorized"}`.

## Roadmap

1. **LLM classifier** with LangChain, traced in LangSmith. `RuleClassifier` is the current Strategy
   behind the same `Classifier` port, so the use case does not change.
2. **n8n workflow**: webhook with Header Auth, signing and sending with retries.
3. **Ticket list** endpoint with keyset pagination.
4. **CI** on GitHub Actions.
5. **Cascade classifier**: rules first, then a small model, then a large model.

## Name

Larawag is the Wardaman name for ε Scorpii, "the signal watcher", approved by the IAU in 2017.

---

[@mssegosende](https://github.com/mssegosende)
