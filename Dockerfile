FROM python:3.12-slim

WORKDIR /app
COPY --from=ghcr.io/astral-sh/uv:0.10.0 /uv /uvx /bin/

COPY pyproject.toml uv.lock ./
COPY src ./src
COPY alembic.ini ./
COPY migrations ./migrations
RUN uv sync --frozen --no-dev

CMD ["uv", "run", "--no-sync", "uvicorn", "watchtower.main:app", "--host", "0.0.0.0", "--port", "8000"]
