# Larawag

Larawag is a guarded intake API: every request is idempotent, traceable end to end, protected by security controls (HMAC request signing, strict validation) and covered by injection tests. It is built with a hexagonal architecture in Python (FastAPI + PostgreSQL), with n8n orchestrating downstream workflows.

> **Work in progress**

## How to run

```bash
cp .env.example .env   # then replace every placeholder
docker compose up -d --build
```

Dev: docker compose up -d --build (uses compose.override.yaml). Prod: set STAGE=prod in .env, then docker compose -f compose.yaml up -d --build

- API: http://127.0.0.1:8000/health
- n8n: http://127.0.0.1:5678

---

[@mssegosende](https://github.com/mssegosende)
