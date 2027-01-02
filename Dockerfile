FROM python:3.15-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1

WORKDIR /app
RUN groupadd --system app && useradd --system --gid app --home-dir /app app

# Patch-level updates for pip/setuptools: the slim base image ships old
# setuptools versions with known CVEs (PYSEC-2025-49 and friends).
COPY --chown=app:app . .
RUN pip install --no-cache-dir --upgrade pip setuptools \
    && pip install --no-cache-dir . \
    && mkdir -p /app/var && chown -R app:app /app/var

USER app
EXPOSE 8000
# The container must bind 0.0.0.0 internally to be reachable; the exposure
# boundary is the host port publishing. docker-compose.yml defaults to
# 127.0.0.1:8000:8000 on the host — publish further only with
# OPTINSHANDEL_API_TOKEN set (X-API-Token) and a gateway in front.
CMD ["uvicorn", "app.api.main:app", "--host", "0.0.0.0", "--port", "8000"]
