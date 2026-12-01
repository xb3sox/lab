# Build context is apps/ (compose: context ../../../apps, dockerfile content-factory/Dockerfile) so the
# web stage can reach apps/factory-web. What is sent is limited by Dockerfile.dockerignore next to this file.

# Stage 1: the web app (apps/factory-web) -> static files. Node never reaches the runtime image.
FROM node:24.22.3-slim@sha256:dc26ae92c9fb15cf6b1d63e20f0944b2efe0f115b20e00be48fb23fceb061c54 AS web
WORKDIR /web
COPY factory-web/package.json factory-web/package-lock.json ./
RUN npm ci --no-audit --no-fund
COPY factory-web/ ./
RUN npm run build

# Stage 2: the API (runtime).
# Pinned base (digest) so a rebuild is reproducible and CVEs are a deliberate bump, not a surprise.
FROM python:3.12-slim@sha256:5e2bdb1b0d542d5039cffb8181c65930093949194a65c365dfb1b0fe13a4fa5b
WORKDIR /app
# slim images ship stale Debian packages; pull the distro security fixes at build time.
# ffmpeg is required by render.py (TTS audio + image slideshow -> MP4); it is the one
# non-Python runtime dependency, so it is installed here and covered by the CVE scan.
RUN apt-get update \
 && apt-get upgrade -y \
 && apt-get install -y --no-install-recommends ffmpeg libass9 fonts-dejavu-core \
 && apt-get clean \
 && rm -rf /var/lib/apt/lists/*
COPY content-factory/requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY content-factory/main.py content-factory/db.py content-factory/creator_schema.py content-factory/jobs.py content-factory/creator_ui.py content-factory/creator_api.py content-factory/approval.py content-factory/publisher.py content-factory/dispatch.py content-factory/provenance.py content-factory/report.py content-factory/providers.py content-factory/render.py content-factory/learning.py content-factory/stock.py content-factory/music.py content-factory/caption.py content-factory/reconcile.py content-factory/upscale.py content-factory/subtitles.py content-factory/lipsync.py content-factory/retention.py content-factory/motion.py content-factory/sfx.py content-factory/beat.py content-factory/media_http.py content-factory/recipes.py content-factory/qc.py content-factory/cloudgen.py content-factory/autoschedule.py content-factory/design.py content-factory/brandplan.py content-factory/autopilot.py content-factory/autoclean.py content-factory/photos.py content-factory/tgapprove.py content-factory/webapi.py content-factory/spa.py content-factory/stage.py content-factory/publicmedia.py content-factory/postiz.py ./
COPY content-factory/fonts ./fonts
# Served by spa.py at /app/ (FACTORY_WEB_DIST defaults to /app/web).
COPY --from=web /web/dist ./web
RUN useradd -u 10001 -m app
USER 10001
EXPOSE 8000
CMD ["uvicorn", "main:app", "--host", "0.0.0.0", "--port", "8000"]
