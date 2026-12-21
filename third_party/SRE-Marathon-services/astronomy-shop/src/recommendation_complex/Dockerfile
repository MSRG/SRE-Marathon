# ...existing code...
# Build stage (switch from alpine to Debian slim so torch wheels work)
FROM python:3.12-slim AS build-venv

RUN apt-get update && apt-get install -y --no-install-recommends \
    build-essential \
    gcc g++ \
    libopenblas-dev \
    liblapack-dev \
    gfortran \
    cmake \
    make \
    curl \
    && rm -rf /var/lib/apt/lists/*

COPY ./src/recommendation/requirements.txt requirements.txt

RUN python -m venv /venv && \
    /venv/bin/pip install --no-cache-dir --upgrade pip setuptools wheel && \
    # install torch wheel from PyTorch index (CPU) first so it succeeds on Debian
    /venv/bin/pip install --no-cache-dir torch --index-url https://download.pytorch.org/whl/cpu && \
    /venv/bin/pip install --no-cache-dir -r requirements.txt

RUN /venv/bin/opentelemetry-bootstrap -a install

# Runtime stage
FROM python:3.12-slim

RUN apt-get update && apt-get install -y --no-install-recommends \
    build-essential gcc g++ libopenblas-dev liblapack-dev gfortran cmake make \
    curl \
    && rm -rf /var/lib/apt/lists/*

COPY --from=build-venv /venv/ /venv/

WORKDIR /app

# Copy files (change paths to src/recommendation_new if that's the correct folder)
COPY ./src/recommendation/demo_pb2_grpc.py demo_pb2_grpc.py
COPY ./src/recommendation/demo_pb2.py demo_pb2.py
COPY ./src/recommendation/logger.py logger.py
COPY ./src/recommendation/metrics.py metrics.py
COPY ./src/recommendation/recommendation_server.py recommendation_server.py

COPY ./src/recommendation/config.py config.py
COPY ./src/recommendation/schemas.py schemas.py
COPY ./src/recommendation/two_tower_model.py two_tower_model.py
COPY ./src/recommendation/feature_store.py feature_store.py
COPY ./src/recommendation/vector_db.py vector_db.py
COPY ./src/recommendation/data_collector.py data_collector.py
COPY ./src/recommendation/ranking_service.py ranking_service.py

EXPOSE ${RECOMMENDATION_PORT}
ENTRYPOINT [ "/venv/bin/opentelemetry-instrument", "/venv/bin/python", "recommendation_server.py" ]
# ...existing code...