FROM ghcr.io/astral-sh/uv:0.13.13@sha256:b22461f453ec935bce4a4c3f81f6a0b108868936a28d19ba268187a561bb27af AS uv
FROM python:3.13-alpine
# Dependencies come from uv. The runtime needs neither pip nor its bootstrap wheel.
RUN apk upgrade --no-cache && python -m pip uninstall --yes pip && rm -r /usr/local/lib/python3.13/ensurepip
WORKDIR /app
ENV PYTHONPATH=/app/src
ENV PATH="/app/.venv/bin:$PATH"
COPY pyproject.toml uv.lock ./
RUN --mount=from=uv,source=/uv,target=/usr/local/bin/uv uv sync --locked --no-dev --no-cache
COPY manage.py ./
COPY src/ ./src/
USER 65534:65534
CMD ["python", "manage.py", "check"]
