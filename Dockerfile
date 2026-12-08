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

# Stage 3: Build the Skyshot plate solver (Rust toolchain stays in this stage only).
# Pinned to a commit + tarball SHA-256: upstream has no tagged releases yet. To upgrade,
# change both values (sha256sum of the archive/<commit>.tar.gz download).
# Built on bookworm so the binary's glibc floor is not newer than the runtime image's.
FROM rust:1-slim-bookworm AS skyshot-builder
ARG SKYSHOT_COMMIT=76f01812fe0fc0fcdcbeba1ab89b339b19e1bc9e
ARG SKYSHOT_SHA256=46ab5b802238466d6c3a490ec146ed33edc30dc31c43bcd12aabf06d16998266
ADD https://github.com/ashtree74/skyshot-solver/archive/${SKYSHOT_COMMIT}.tar.gz /tmp/skyshot.tar.gz
RUN echo "${SKYSHOT_SHA256}  /tmp/skyshot.tar.gz" | sha256sum -c - \
    && mkdir /src && tar -xzf /tmp/skyshot.tar.gz -C /src --strip-components=1
WORKDIR /src
RUN cargo build --release --locked

# Stage 4: Runtime image
FROM python:3.11-slim
WORKDIR /app

# Skyshot binary plus its stdlib-only index downloader and pinned release catalogue.
# The ~840 MB index itself is NOT baked in; it lives in the /app/skyshot-index volume
# (see docker-compose.yml for the one-time download command).
COPY --from=skyshot-builder /src/target/release/skyshot /usr/local/bin/skyshot
COPY --from=skyshot-builder /src/tools /opt/skyshot/tools
COPY --from=skyshot-builder /src/provenance /opt/skyshot/provenance
COPY --from=skyshot-builder /src/LICENSE /src/NOTICE /src/THIRD_PARTY_NOTICES.md /opt/skyshot/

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
#   /app/skyshot-index  Skyshot plate-solving index (optional, downloaded once)
#   /app/user-images    your own sky photos (optional, bind-mount a host folder read-only)
# MSO_SERVER_MODE locks down endpoints that run executables or browse the host filesystem,
# so the Skyshot index and photo folder locations are set here by the operator rather
# than through the API.
ENV MSO_DATA_DIR=/app/data \
    MSO_CACHE_DIR=/app/image_cache \
    MSO_SKYSHOT_INDEX=/app/skyshot-index \
    MSO_USER_IMAGES_DIR=/app/user-images \
    MSO_SERVER_MODE=1 \
    PYTHONUNBUFFERED=1

RUN useradd --create-home --uid 10001 mso \
    && mkdir -p /app/data /app/image_cache /app/skyshot-index /app/user-images \
    && chown -R mso:mso /app/data /app/image_cache /app/skyshot-index
# The entrypoint starts as root, repairs ownership of volumes created by older (root)
# images, then drops to the mso user before starting the app.
COPY --chmod=0755 docker-entrypoint.sh /usr/local/bin/docker-entrypoint.sh
ENTRYPOINT ["/usr/local/bin/docker-entrypoint.sh"]

EXPOSE 8000

CMD ["uvicorn", "backend.main:app", "--host", "0.0.0.0", "--port", "8000"]
