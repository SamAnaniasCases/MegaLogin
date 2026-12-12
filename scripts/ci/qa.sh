#!/usr/bin/env bash
set -euo pipefail
uv sync --locked
uv run --locked ruff format --check .
uv run --locked ruff check .
uv run --locked mypy src manage.py

export DJANGO_SECRET_KEY="$(openssl rand -hex 48)"
export POSTGRES_PASSWORD="$(openssl rand -hex 32)"
export CREDENTIAL_PUBLIC_KEY="$(uv run --locked python -c "import base64; from nacl.public import PrivateKey; print(base64.b64encode(bytes(PrivateKey.generate().public_key)).decode())")"
export CREDENTIAL_KEY_VERSION="ci-v1"
export MEGA_MODE="simulated"
export MEGA_LIVE_ENABLED=false
export MEGA_SCHEDULING_ENABLED=false
export NOTICE_MODE=simulated
database="megalogin-qa-$(openssl rand -hex 8)"
trap 'docker rm -fv "$database" >/dev/null 2>&1 || true' EXIT
bash scripts/ci/postgres.sh "$database" runner
uv run --locked python manage.py check
(
  unset CREDENTIAL_PUBLIC_KEY CREDENTIAL_KEY_VERSION
  export CREDENTIAL_PRIVATE_KEY="$(uv run --locked python -c "import base64; from nacl.public import PrivateKey; print(base64.b64encode(bytes(PrivateKey.generate())).decode())")"
  uv run --locked python manage.py check --settings=megalogin.config.worker
)
uv run --locked python manage.py makemigrations --check --dry-run
uv run --locked python manage.py migrate --noinput
uv run --locked python manage.py migrate --check
uv run --locked python manage.py check --deploy --fail-level WARNING --settings=megalogin.config.ci_deploy
uv run --locked playwright install --with-deps chromium
uv run --locked pytest -q
