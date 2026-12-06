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
docker image save --output "$scratch/image.tar" "$image"
docker run --rm -v "$scratch:/scan:ro" \
  aquasec/trivy:0.77.0@sha256:6c905f47039ccead7e05e9c452b9a880e02d5a410d7eb6b70fa71fd9f7f54a36 \
  image --no-progress --scanners vuln --exit-code 1 --input /scan/image.tar
