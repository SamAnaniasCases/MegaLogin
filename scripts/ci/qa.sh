#!/usr/bin/env bash
set -euo pipefail
uv sync --locked
uv run --locked ruff format --check .
uv run --locked ruff check .
uv run --locked mypy src manage.py

export DJANGO_SECRET_KEY="$(openssl rand -hex 48)"
export POSTGRES_PASSWORD="$(openssl rand -hex 32)"
database="megalogin-qa-$(openssl rand -hex 8)"
trap 'docker rm -fv "$database" >/dev/null 2>&1 || true' EXIT
bash scripts/ci/postgres.sh "$database" runner
uv run --locked python manage.py check
uv run --locked python manage.py makemigrations --check --dry-run
uv run --locked python manage.py migrate --noinput
uv run --locked python manage.py migrate --check
uv run --locked python manage.py check --deploy --fail-level WARNING --settings=megalogin.config.ci_deploy
uv run --locked playwright install --with-deps chromium
uv run --locked pytest -q
