#!/usr/bin/env bash
# Dump the PostgreSQL database to a timestamped gzip file.
#
#   ./scripts/backup.sh [output-directory]
#
# Docker Compose deployment: runs pg_dump inside the db container.
# Native deployment: set PGHOST/PGUSER/PGDATABASE and it uses the local client.
set -euo pipefail

OUT_DIR="${1:-./backups}"
RETAIN_DAYS="${RETAIN_DAYS:-14}"
STAMP="$(date -u +%Y%m%dT%H%M%SZ)"
mkdir -p "$OUT_DIR"

DB_USER="${POSTGRES_USER:-housing}"
DB_NAME="${POSTGRES_DB:-housing}"
TARGET="$OUT_DIR/housing-$STAMP.sql.gz"

if docker compose ps db --status running >/dev/null 2>&1 && [ -n "$(docker compose ps -q db 2>/dev/null)" ]; then
  echo "Backing up via docker compose -> $TARGET"
  docker compose exec -T db pg_dump -U "$DB_USER" -d "$DB_NAME" --clean --if-exists | gzip > "$TARGET"
else
  echo "Backing up via local pg_dump -> $TARGET"
  pg_dump -U "$DB_USER" -d "$DB_NAME" --clean --if-exists | gzip > "$TARGET"
fi

echo "Wrote $TARGET ($(du -h "$TARGET" | cut -f1))"

# Prune old dumps.
find "$OUT_DIR" -name 'housing-*.sql.gz' -mtime "+$RETAIN_DAYS" -print -delete
