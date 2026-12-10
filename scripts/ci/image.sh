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
docker run --rm --network "container:$database" \
  --env DJANGO_SECRET_KEY --env POSTGRES_PASSWORD \
  --env CREDENTIAL_PUBLIC_KEY --env CREDENTIAL_KEY_VERSION \
  "$image" python manage.py migrate --noinput
docker run --rm --network "container:$database" \
  --env DJANGO_SECRET_KEY --env POSTGRES_PASSWORD \
  --env CREDENTIAL_PUBLIC_KEY --env CREDENTIAL_KEY_VERSION \
  "$image" python manage.py check
docker run --rm "$image" \
  python -c "import zoneinfo; assert zoneinfo.ZoneInfo('America/New_York'); assert len(zoneinfo.available_timezones()) > 400"
worker_private_key="$(openssl rand -base64 32)"
env CREDENTIAL_PRIVATE_KEY="$worker_private_key" \
  docker run --rm --network "container:$database" \
  --env DJANGO_SECRET_KEY --env POSTGRES_PASSWORD \
  --env CREDENTIAL_PRIVATE_KEY \
  "$image" python manage.py check --settings=megalogin.config.worker
worker_sched_output="$(
  env CREDENTIAL_PRIVATE_KEY="$worker_private_key" \
    docker run --rm --network "container:$database" \
    --env DJANGO_SECRET_KEY --env POSTGRES_PASSWORD \
    --env CREDENTIAL_PRIVATE_KEY \
    "$image" python manage.py run_scheduled_mega_runs --settings=megalogin.config.worker
)"
if ! grep -Fq '"processed": 0' <<<"$worker_sched_output"; then
  echo "Expected run_scheduled_mega_runs worker check to output processed: 0, got: $worker_sched_output" >&2
  exit 1
fi
worker_manual_output="$(
  env CREDENTIAL_PRIVATE_KEY="$worker_private_key" \
    docker run --rm --network "container:$database" \
    --env DJANGO_SECRET_KEY --env POSTGRES_PASSWORD \
    --env CREDENTIAL_PRIVATE_KEY \
    "$image" python manage.py run_manual_mega_tests --settings=megalogin.config.worker
)"
if ! grep -Fq '"processed": 0' <<<"$worker_manual_output"; then
  echo "Expected run_manual_mega_tests worker check to output processed: 0, got: $worker_manual_output" >&2
  exit 1
fi
set +e
negative_check_output="$(
  env CREDENTIAL_PRIVATE_KEY="$worker_private_key" \
    docker run --rm --network "container:$database" \
    --env DJANGO_SECRET_KEY --env POSTGRES_PASSWORD \
    --env CREDENTIAL_PUBLIC_KEY --env CREDENTIAL_KEY_VERSION \
    --env CREDENTIAL_PRIVATE_KEY \
    "$image" python manage.py check 2>&1
)"
negative_check_status=$?
set -e
unset worker_private_key
if [ "$negative_check_status" -eq 0 ] || ! grep -Fq "megalogin.mega.E003" <<<"$negative_check_output"; then
  echo "Expected web check with CREDENTIAL_PRIVATE_KEY to fail with megalogin.mega.E003 (exit=$negative_check_status)" >&2
  exit 1
fi
docker image save --output "$scratch/image.tar" "$image"
docker run --rm -v "$scratch:/scan:ro" \
  aquasec/trivy:0.77.0@sha256:6c905f47039ccead7e05e9c452b9a880e02d5a410d7eb6b70fa71fd9f7f54a36 \
  image --no-progress --scanners vuln --exit-code 1 --input /scan/image.tar
