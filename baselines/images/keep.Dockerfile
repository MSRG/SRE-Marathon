# Keep requires its own image because it uses pydantic v1.
FROM python:3.12-slim

RUN useradd --create-home --uid 1000 agent

WORKDIR /app
COPY requirements.txt /app/requirements.txt
RUN pip install --no-cache-dir -r /app/requirements.txt

COPY keep/ /app/keep/
COPY baselines/ /app/baselines/

ENV PYTHONPATH=/app \
    PYTHONUNBUFFERED=1

USER agent
