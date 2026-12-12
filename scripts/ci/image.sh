#!/usr/bin/env bash
set -euo pipefail
export DJANGO_SECRET_KEY="$(openssl rand -hex 48)"
export POSTGRES_PASSWORD="$(openssl rand -hex 32)"
export CREDENTIAL_PUBLIC_KEY="$(openssl rand -base64 32)"
export CREDENTIAL_KEY_VERSION="ci-v1"
database="megalogin-image-$(openssl rand -hex 8)"
scratch=$(mktemp -d)
cleanup() {
  docker rm -fv "$database" >/dev/null 2>&1 || true
  rm -f "$scratch/image.tar" "$scratch/id"
  rmdir "$scratch"
}
trap cleanup EXIT
docker build --iidfile "$scratch/id" .
image=$(cat "$scratch/id")
echo "Candidate image $image"
bash scripts/ci/postgres.sh "$database" container
export MEGA_MODE=simulated
export MEGA_LIVE_ENABLED=false
export MEGA_SCHEDULING_ENABLED=false
export NOTICE_MODE=simulated
run_in_image() {
  docker run --rm --network "container:$database" \
    --env DJANGO_SECRET_KEY --env POSTGRES_PASSWORD \
    --env MEGA_MODE --env MEGA_LIVE_ENABLED --env MEGA_SCHEDULING_ENABLED \
    --env NOTICE_MODE "$@"
}
web() {
  run_in_image --env CREDENTIAL_PUBLIC_KEY --env CREDENTIAL_KEY_VERSION \
    "$image" python manage.py "$@"
}
worker() {
  run_in_image --env CREDENTIAL_PRIVATE_KEY "$image" python manage.py "$@" \
    --settings=megalogin.config.worker
}
check_empty() {
  local output
  output="$(worker "$1")"
  if ! grep -Fq "\"$2\": 0" <<<"$output"; then
    echo "Expected $1 to report zero $2" >&2
    exit 1
  fi
}
expect_error() {
  local expected="$1" output
  shift
  if output="$("$@" 2>&1)" || ! grep -Fq "$expected" <<<"$output"; then
    echo "Expected check to fail with $expected" >&2
    exit 1
  fi
}
web migrate --noinput
web check
docker run --rm "$image" \
  python -c "import zoneinfo; assert zoneinfo.ZoneInfo('America/New_York'); assert len(zoneinfo.available_timezones()) > 400"
NOTICE_MODE=invalid expect_error megalogin.activity.E001 web check
(
  export CREDENTIAL_PRIVATE_KEY="$(openssl rand -base64 32)"
  worker check
  check_empty run_scheduled_mega_runs processed
  check_empty run_manual_mega_tests processed
  check_empty deliver_owner_notices processed
  check_empty prune_activity_history pruned
  NOTICE_MODE=invalid expect_error megalogin.activity.E001 worker deliver_owner_notices
  expect_error megalogin.mega.E003 run_in_image \
    --env CREDENTIAL_PUBLIC_KEY --env CREDENTIAL_KEY_VERSION \
    --env CREDENTIAL_PRIVATE_KEY "$image" python manage.py check
)
docker image save --output "$scratch/image.tar" "$image"
docker run --rm -v "$scratch:/scan:ro" \
  aquasec/trivy:0.77.0@sha256:6c905f47039ccead7e05e9c452b9a880e02d5a410d7eb6b70fa71fd9f7f54a36 \
  image --no-progress --scanners vuln --exit-code 1 --input /scan/image.tar
