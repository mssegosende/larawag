CREATE DATABASE larawag;
\connect larawag

CREATE TABLE idempotency_keys (
  key          TEXT PRIMARY KEY,
  status       TEXT NOT NULL CHECK (status IN ('processing','done','failed')),
  trace_id     UUID NOT NULL,
  locked_until TIMESTAMPTZ NOT NULL,
  result       JSONB,
  created_at   TIMESTAMPTZ NOT NULL DEFAULT now(),
  updated_at   TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE TABLE tickets (
  id              BIGSERIAL PRIMARY KEY,
  idempotency_key TEXT NOT NULL UNIQUE REFERENCES idempotency_keys(key),
  trace_id        UUID NOT NULL,
  category        TEXT NOT NULL CHECK (category IN ('billing','bug','account','other')),
  urgent          BOOLEAN NOT NULL DEFAULT false,
  needs_review    BOOLEAN NOT NULL DEFAULT false,
  message         TEXT NOT NULL,
  created_at      TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX tickets_created_at_id_idx ON tickets (created_at DESC, id DESC);
CREATE TABLE events (
  id               BIGSERIAL PRIMARY KEY,
  trace_id         UUID NOT NULL,
  idempotency_key  TEXT,
  n8n_execution_id TEXT,
  step             TEXT NOT NULL,
  status           TEXT NOT NULL,
  detail           JSONB,
  created_at       TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX events_trace_id_idx ON events (trace_id);
CREATE INDEX events_idempotency_key_idx ON events (idempotency_key);
CREATE INDEX events_n8n_execution_id_idx ON events (n8n_execution_id);
CREATE TABLE workflow_logs (
  id             BIGSERIAL PRIMARY KEY,
  created_at     TIMESTAMPTZ NOT NULL DEFAULT now(),
  level          TEXT NOT NULL CHECK (level IN ('error','warning','info','success')),
  workflow_name  TEXT,
  workflow_id    TEXT NOT NULL,
  execution_id   TEXT NOT NULL,
  execution_mode TEXT,
  node_name      TEXT,
  message        TEXT,
  context_data   JSONB
);
CREATE INDEX workflow_logs_workflow_id_idx ON workflow_logs (workflow_id);
CREATE INDEX workflow_logs_execution_id_idx ON workflow_logs (execution_id);
CREATE INDEX workflow_logs_level_idx ON workflow_logs (level);
