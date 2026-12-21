FROM python:3.12-slim

RUN useradd --create-home --uid 1000 agent

WORKDIR /app
COPY requirements.txt /tmp/orbit-requirements.txt
RUN pip install --no-cache-dir --requirement /tmp/orbit-requirements.txt
COPY baselines/ /app/baselines/

ENV PYTHONPATH=/app \
    PYTHONUNBUFFERED=1

USER agent
