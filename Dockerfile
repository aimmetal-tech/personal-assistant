FROM python:3.12-slim@sha256:d348349087e79cfc52b4a3eda389c62ff9cee8f71f01cafb9e0f4e3e7eb70c14 AS base
ENV PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1 PATH="/app/.venv/bin:$PATH" TZ=Asia/Shanghai
WORKDIR /app

FROM base AS build
COPY --from=ghcr.io/astral-sh/uv:0.13.5@sha256:32a7bb39b496babbd997b0a39a4d66c126bdaf5661b302bf6f06abda8deca6ff /uv /usr/local/bin/uv
COPY pyproject.toml uv.lock ./
RUN uv sync --locked --no-dev --no-install-project --no-cache
COPY assistant assistant
COPY web web
COPY migrations migrations
RUN mkdir evals && touch evals/__init__.py && uv sync --locked --no-dev --no-editable --no-cache

FROM base
COPY --from=build /app/.venv .venv
COPY alembic.ini ./
COPY migrations migrations
RUN mkdir /data && chown 10001:10001 /data
USER 10001:10001
CMD ["web-production"]
