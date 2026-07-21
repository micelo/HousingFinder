#!/usr/bin/env bash
# Restore the PostgreSQL database from a dump produced by backup.sh.
#
#   ./scripts/restore.sh backups/housing-20260721T101500Z.sql.gz
#
# This OVERWRITES the current database. Stop the app first so no cycle
# writes while the restore is in progress.
set -euo pipefail

DUMP="${1:?usage: restore.sh <dump.sql.gz>}"
[ -f "$DUMP" ] || { echo "no such file: $DUMP" >&2; exit 1; }

DB_USER="${POSTGRES_USER:-housing}"
DB_NAME="${POSTGRES_DB:-housing}"

read -r -p "This will overwrite database '$DB_NAME'. Continue? [y/N] " reply
[[ "$reply" =~ ^[Yy]$ ]] || { echo "aborted"; exit 1; }

if [ -n "$(docker compose ps -q db 2>/dev/null)" ]; then
  echo "Stopping app container…"
  docker compose stop app || true
  echo "Restoring into the db container…"
  gunzip -c "$DUMP" | docker compose exec -T db psql -U "$DB_USER" -d "$DB_NAME"
  echo "Starting app container…"
  docker compose start app
else
  echo "Restoring via local psql…"
  gunzip -c "$DUMP" | psql -U "$DB_USER" -d "$DB_NAME"
fi

echo "Restore complete."
