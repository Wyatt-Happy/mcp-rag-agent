#!/bin/sh
# Executed by the PostgreSQL image on a new data volume only.
set -eu
export WORKSPACE_PASSWORD="$(cat /db-auth/client)"
psql -v ON_ERROR_STOP=1 --username "$POSTGRES_USER" --dbname "$POSTGRES_DB" <<'SQL'
\getenv client_password WORKSPACE_PASSWORD
CREATE ROLE workspace LOGIN PASSWORD :'client_password' NOSUPERUSER NOCREATEROLE NOCREATEDB;
ALTER SCHEMA public OWNER TO workspace;
GRANT CONNECT ON DATABASE workspace TO workspace;
SQL
unset WORKSPACE_PASSWORD
