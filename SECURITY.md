# Security

What Larawag protects against today, and what it does not yet.

## What is in place

### Request signing (HMAC-SHA256)

`POST /messages` and `GET /events` require two headers:

| Header        | Value                                                |
|---------------|------------------------------------------------------|
| `X-Timestamp` | Unix time in whole seconds (ASCII digits only)       |
| `X-Signature` | `hex(HMAC-SHA256(HMAC_SECRET, signed_payload))`      |

```
signed_payload = "<X-Timestamp>\n<METHOD>\n<path_with_query>\n<Idempotency-Key or empty>\n"
                 + raw body
```

- `METHOD` is upper case (`POST`, `GET`).
- `path_with_query` is the path and query string exactly as sent on the wire, percent-encoding
  included, e.g. `/events?trace_id=...`; just the path when there is no query.
- The `Idempotency-Key` line is empty when the header is absent (absent and empty sign the same).
- `GET` requests sign an empty body.

A signature is therefore bound to one method, one path and query, one idempotency key and one
body: it can't be reused for another `/events` query, another endpoint, another method, or a
`POST` with a different key. It is checked on the raw bytes, before the JSON is parsed, and
compared in constant time (`hmac.compare_digest`). Every failure
(missing header, bad timestamp, wrong signature) gets the same `401 {"detail": "unauthorized"}`,
so a caller can't tell which check failed.

Code: `backend/app/adapters/inbound/signature.py`.

### Replay window

A timestamp more than 300 seconds away from the server clock, past or future, is rejected.
A captured request stops working after 5 minutes.

### Body size limit

Bodies over 64 KB get `413` before the signature is checked or anything is parsed. Both the
declared `Content-Length` and the bytes that actually arrive are counted, so a chunked or
mislabelled request can't get past the limit. 64 KB leaves room for a 4,000-character message
even when every character is JSON-escaped (`\uXXXX\uXXXX`, 12 bytes); Pydantic still caps the
text at 4,000 characters.

### Strict validation without echoing input

Request bodies reject unknown fields and enforce types and lengths. A `422` lists only each
error's location and message; it never returns the rejected value, which could be the
message text.

### Parameterized queries

Every SQL statement passes values as query parameters (`%s` with psycopg). The only
interpolated SQL is a column name picked from a fixed pair in code, never from input.

### Least-privilege database role

The api connects as `APP_DB_USER`, created by `db/init/02-app-role.sh` with:

- `CONNECT` on the `larawag` database only (`PUBLIC` loses `CONNECT` on `larawag`, `n8n` and `postgres`);
- `USAGE` on schema `public`, with no `CREATE`;
- `SELECT`, `INSERT`, `UPDATE`, `DELETE` on `idempotency_keys`, `tickets`, `events`, `workflow_logs`;
- `USAGE`, `SELECT` on those tables' sequences;
- no superuser, `CREATEDB`, `CREATEROLE`, replication or RLS bypass.

A SQL injection, if one were ever found, could not create or drop objects, change roles or
read n8n's database. The `POSTGRES_USER` superuser is used only by the init scripts and by n8n.

### No message text in logs or events

Logs and the `events` table hold metadata only (trace id, step, status, category, ticket id).
Errors are logged by exception type, never by message, since an exception message can carry
the text. `GET /events` returns only an allow-list of detail keys.

### Security headers

Every response, including errors, carries:

```
X-Content-Type-Options: nosniff
X-Frame-Options: DENY
Referrer-Policy: no-referrer
Cache-Control: no-store
```

### Secrets

Credentials come from the environment, are held as `SecretStr` (kept out of reprs and
tracebacks) and are never committed: `.env` is git-ignored.

## What is missing

- **Rate limiting.** Nothing limits how many requests a client can send, signed or not.
  Unsigned requests are cheap to reject, but a holder of the secret can flood the api.
- **TLS when deployed.** The api speaks plain HTTP and binds to `127.0.0.1`. Any deployment
  beyond localhost needs a TLS-terminating proxy in front; the signature authenticates
  requests but does not encrypt them.
- **Secret rotation.** There is one `HMAC_SECRET` and no way to accept an old and a new key
  at the same time, so rotating it means downtime for clients. The same applies to the
  database passwords.

### Known limits of the signature scheme

- **No nonce.** Within the 5-minute window an identical request can be replayed. For `POST`,
  the signed idempotency key makes a replay return the original ticket instead of a new one.
- **Tracing headers are not signed.** `X-Trace-Id` and `X-N8N-Execution-Id` can be changed on
  a captured request; they only label the trace and events, never what gets processed.
