# Stage 1: Build the Vue.js Frontend
FROM node:20-alpine AS frontend-builder
WORKDIR /app/frontend

COPY frontend/package*.json frontend/.npmrc ./
RUN npm ci --ignore-scripts

COPY frontend/ ./
RUN npm run build

# Stage 2: Build Python wheels (compilers stay in this stage only)
FROM python:3.11-slim AS python-builder
WORKDIR /build
RUN apt-get update && apt-get install -y --no-install-recommends build-essential \
    && rm -rf /var/lib/apt/lists/*
COPY requirements.txt .
RUN pip wheel --no-cache-dir --wheel-dir /wheels -r requirements.txt

# Stage 3: Runtime image
FROM python:3.11-slim
WORKDIR /app

COPY --from=python-builder /wheels /wheels
COPY requirements.txt .
RUN pip install --no-cache-dir --no-index --find-links=/wheels -r requirements.txt \
    && rm -rf /wheels

COPY backend/ backend/
COPY catalogs/ catalogs/
COPY settings_default.yaml .
COPY components.yaml .
COPY --from=frontend-builder /app/frontend/dist frontend/dist

# All mutable state goes to two volume-backed directories:
#   /app/data         settings_user.yaml, favorites.yaml, ephemerides.json, user_sky_images.json
#   /app/image_cache  downloaded survey images and atlas tiles
# MSO_SERVER_MODE locks down endpoints that run executables or browse the host filesystem.
ENV MSO_DATA_DIR=/app/data \
    MSO_CACHE_DIR=/app/image_cache \
    MSO_SERVER_MODE=1 \
    PYTHONUNBUFFERED=1

RUN useradd --create-home --uid 10001 mso \
    && mkdir -p /app/data /app/image_cache \
    && chown -R mso:mso /app/data /app/image_cache
USER mso

EXPOSE 8000

CMD ["uvicorn", "backend.main:app", "--host", "0.0.0.0", "--port", "8000"]
