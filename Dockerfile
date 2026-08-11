# Stage 1: Build dependencies
FROM python:3.12-slim-bookworm AS builder

WORKDIR /app

RUN apt-get update && apt-get install -y --no-install-recommends \
    build-essential && rm -rf /var/lib/apt/lists/*

COPY requirements.txt .
RUN pip install --no-cache-dir --upgrade pip && pip install --no-cache-dir -r requirements.txt

# CI target: Cloud Build stops here unless the complete backend suite passes.
FROM builder AS tester

COPY requirements-dev.txt .
RUN pip install --no-cache-dir -r requirements-dev.txt
COPY . .
RUN python -m pytest -q

# Stage 2: Clean runtime environment
FROM python:3.12-slim-bookworm AS runner

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1

WORKDIR /app

# Install only runtime packages. Base-image updates are picked up by regular rebuilds.
RUN apt-get update && apt-get install -y --no-install-recommends \
    curl tesseract-ocr && \
    rm -rf /var/lib/apt/lists/*

# Copy installed Python packages and binaries from the builder stage
COPY --from=builder /usr/local/lib/python3.12/site-packages /usr/local/lib/python3.12/site-packages
COPY --from=builder /usr/local/bin /usr/local/bin

# Remove pip, setuptools, and ensurepip bundled wheels to fix pip package vulnerabilities
RUN rm -rf /usr/local/lib/python3.12/ensurepip && \
    rm -rf /usr/local/bin/pip* && \
    rm -rf /usr/local/lib/python3.12/site-packages/pip* && \
    rm -rf /usr/local/lib/python3.12/site-packages/setuptools*

# Create a restricted system user and group (GID/UID 999)
RUN groupadd -g 999 appgroup && \
    useradd -r -u 999 -g appgroup appuser

COPY --chown=appuser:appgroup . .

# Run container as the restricted user
USER appuser

HEALTHCHECK --interval=30s --timeout=5s --retries=3 \
  CMD curl -f http://localhost:${PORT:-8000}/health || exit 1

CMD ["sh", "-c", "uvicorn app.main:app --host 0.0.0.0 --port ${PORT:-8000}"]
