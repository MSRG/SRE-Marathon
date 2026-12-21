FROM python:3.12-slim

RUN useradd --create-home --uid 1000 agent

WORKDIR /app
COPY opensre/ /tmp/opensre/
RUN pip install --no-cache-dir /tmp/opensre && rm -rf /tmp/opensre
COPY baselines/ /app/baselines/

ENV PYTHONPATH=/app \
    PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1

USER agent
