#!/bin/sh
# Least-privilege role for the api: read/write rows in the four Larawag tables, nothing else.
# Runs once, after 01-schema.sql, only when the postgres data volume is empty.
# No `set -eu`: if this file isn't executable the entrypoint sources it, and the
# options would leak into the entrypoint. It already runs with `set -e`.

: "${APP_DB_USER:?APP_DB_USER is required}"
: "${APP_DB_PASSWORD:?APP_DB_PASSWORD is required}"

# Values go in as psql variables (:"name" quotes an identifier, :'name' a literal),
# never pasted into the SQL by the shell. The quoted heredoc stops shell expansion.
psql -v ON_ERROR_STOP=1 --no-psqlrc \
  --username "$POSTGRES_USER" --dbname larawag \
  --set app_user="$APP_DB_USER" \
  --set app_password="$APP_DB_PASSWORD" <<'SQL'
CREATE ROLE :"app_user" LOGIN PASSWORD :'app_password'
  NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION NOBYPASSRLS;

-- PUBLIC gets CONNECT and TEMP on every database by default: take them back,
-- so the app role can reach larawag only, and n8n's database not at all.
REVOKE ALL ON DATABASE larawag FROM PUBLIC;
REVOKE ALL ON DATABASE n8n FROM PUBLIC;
REVOKE ALL ON DATABASE postgres FROM PUBLIC;
GRANT CONNECT ON DATABASE larawag TO :"app_user";

-- Postgres 15+ no longer grants CREATE on schema public to PUBLIC; revoke anyway
-- so the role stays unable to create objects if the image or defaults change.
REVOKE CREATE ON SCHEMA public FROM PUBLIC;
GRANT USAGE ON SCHEMA public TO :"app_user";

GRANT SELECT, INSERT, UPDATE, DELETE
   ON idempotency_keys, tickets, events, workflow_logs
   TO :"app_user";
GRANT USAGE, SELECT
   ON SEQUENCE tickets_id_seq, events_id_seq, workflow_logs_id_seq
   TO :"app_user";
SQL
