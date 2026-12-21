FROM python:3.12-slim

RUN useradd --create-home --uid 1000 agent

RUN pip install --no-cache-dir "mcp>=2,<3"

WORKDIR /app
COPY claude /usr/local/bin/claude
COPY baselines/ /app/baselines/

ENV PYTHONPATH=/app \
    PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1

USER agent
