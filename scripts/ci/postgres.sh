#!/usr/bin/env bash
# The caller owns the unique container name and teardown.
set -euo pipefail
: "${POSTGRES_PASSWORD:?Set an ephemeral database password}"
case "$2" in
  runner) port=5432; publish=(--publish 127.0.0.1:55432:5432) ;;
  container) port=55432; publish=() ;;
  *) echo "Expected runner or container database access" >&2; exit 2 ;;
esac
docker run --detach --name "$1" "${publish[@]}" \
  --tmpfs /var/lib/postgresql/data:rw --env POSTGRES_PASSWORD \
  --env POSTGRES_USER=megalogin --env POSTGRES_DB=megalogin \
  postgres:17 -p "$port" >/dev/null
for attempt in {1..60}; do
  if docker exec "$1" pg_isready -q -h 127.0.0.1 -p "$port" -U megalogin -d megalogin; then
    exit 0
  fi
  sleep 1
done
echo 'PostgreSQL readiness timed out' >&2
exit 1
