# Build-time model downloads are pinned and verified; runtime uses local files only.
FROM python:3.12-slim AS model

ARG REVISION=5c38ec7c405ec4b44b94cc5a9bb96e735b38267a
ARG MODEL_SHA256=828e1496d7fabb79cfa4dcd84fa38625c0d3d21da474a00f08db0f559940cf35
ARG TOKENIZER_SHA256=d241a60d5e8f04cc1b2b3e9ef7a4921b27bf526d9f6050ab90f9267a1f9e5c66

RUN python - <<PY
import hashlib, pathlib, urllib.request

base = "https://huggingface.co/BAAI/bge-small-en-v1.5/resolve/${REVISION}/"
target = pathlib.Path("/model")
target.mkdir()
for path, expected in (("onnx/model.onnx", "${MODEL_SHA256}"), ("tokenizer.json", "${TOKENIZER_SHA256}")):
    data = urllib.request.urlopen(base + path, timeout=600).read()
    found = hashlib.sha256(data).hexdigest()
    if found != expected:
        raise SystemExit(f"{path}: sha256 {found} is not the pinned {expected}")
    (target / pathlib.Path(path).name).write_bytes(data)
PY

FROM python:3.12-slim

RUN useradd --create-home --uid 1000 agent

WORKDIR /app
COPY requirements.txt /app/requirements.txt
RUN pip install --no-cache-dir --no-deps -r /app/requirements.txt \
    && ! python -c "import huggingface_hub" 2>/dev/null

COPY --from=model /model/ /opt/opsmem/bge-small-en-v1.5/
COPY baselines/ /app/baselines/
RUN chmod -R a+rX /app/baselines /opt/opsmem

ENV PYTHONPATH=/app \
    PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1

USER agent
