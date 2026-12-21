FROM python:3.12-slim

RUN useradd --create-home --uid 1000 agent

COPY codex/codex-x86_64-unknown-linux-musl /usr/local/bin/codex
RUN chmod 0755 /usr/local/bin/codex

WORKDIR /app
COPY requirements.txt /tmp/requirements.txt
RUN pip install --no-cache-dir -r /tmp/requirements.txt && rm /tmp/requirements.txt
COPY baselines/ /app/baselines/

ENV PYTHONPATH=/app \
    PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1

USER agent
