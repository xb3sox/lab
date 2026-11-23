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
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY main.py db.py creator_schema.py jobs.py creator_ui.py creator_api.py approval.py publisher.py dispatch.py provenance.py report.py providers.py render.py learning.py stock.py music.py caption.py reconcile.py upscale.py subtitles.py lipsync.py retention.py motion.py sfx.py beat.py media_http.py recipes.py qc.py cloudgen.py autoschedule.py design.py brandplan.py autopilot.py autoclean.py photos.py tgapprove.py ./
COPY fonts ./fonts
RUN useradd -u 10001 -m app
USER 10001
EXPOSE 8000
CMD ["uvicorn", "main:app", "--host", "0.0.0.0", "--port", "8000"]
