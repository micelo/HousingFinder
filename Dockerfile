# Matches the interpreter used in development (CPython 3.14).
FROM python:3.14-slim AS base

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PIP_NO_CACHE_DIR=1

WORKDIR /app

# Build tools are only needed while installing wheels, so keep them out of
# the final image layer set by removing them in the same step.
RUN apt-get update \
    && apt-get install -y --no-install-recommends build-essential libpq5 \
    && rm -rf /var/lib/apt/lists/*

COPY requirements.txt ./
RUN pip install --no-cache-dir -r requirements.txt \
    && apt-get purge -y --auto-remove build-essential

COPY alembic.ini ./
COPY migrations ./migrations
COPY app ./app
COPY scripts ./scripts
COPY config.example.yaml ./config.example.yaml

# Run as a non-root user with no write access to the code.
RUN useradd --system --create-home --uid 10001 monitor \
    && chown -R monitor:monitor /app
USER monitor

# Fails the container when the DB is unreachable or cycles have stalled.
HEALTHCHECK --interval=2m --timeout=20s --start-period=45s --retries=3 \
    CMD ["python", "-m", "app.main", "healthcheck"]

ENTRYPOINT ["python", "-m", "app.main"]
CMD ["run"]
