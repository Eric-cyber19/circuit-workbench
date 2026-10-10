# ---- 1. build the React frontend
FROM node:22-slim AS web
WORKDIR /web
COPY web/package.json web/package-lock.json ./
RUN npm ci --no-audit --no-fund
COPY web/ ./
RUN npm run build

# ---- 2. Python app + ngspice
FROM python:3.12-slim
RUN apt-get update \
    && apt-get install -y --no-install-recommends ngspice \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app
COPY pyproject.toml README.md ./
COPY workbench/ workbench/
# editable install: the app finds examples/ and web/dist next to its source
RUN pip install --no-cache-dir -e ".[server]"
COPY examples/ examples/
COPY benchmark/ benchmark/
COPY --from=web /web/dist web/dist

# spend counters live here; mount a persistent disk at /data to keep them across restarts
ENV HOST=0.0.0.0 \
    PORT=8000 \
    WORKBENCH_STATE_DIR=/data \
    WORKBENCH_TRUST_PROXY=1 \
    PYTHONUNBUFFERED=1
RUN mkdir -p /data && useradd --create-home app && chown -R app /data /app
USER app
EXPOSE 8000
CMD ["python", "-m", "workbench", "serve"]
