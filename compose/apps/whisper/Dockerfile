# syntax=docker/dockerfile:1
# Local whisper.cpp server (ggml-org/whisper.cpp v1.9.5). The upstream `whisper-asr` image was stale
# (62 CRITICAL) and every candidate rebuild lives on ghcr.io, whose blobs are throttled to ~7 MB/min
# here, so this image is built locally from a GitHub source tarball (fast on this host).
# Base pinned by digest: rebuilds are a deliberate bump, not a CVE surprise. A locally built image
# has no registry digest to pin; that is the same documented exception as content-factory:0.1.0
# in docs/SECURITY-SCAN.md ("pin every image" holds for pulled images).

# ---- stage 1: build ---------------------------------------------------------
FROM debian:bookworm-slim@sha256:734a72b3d6142a71993b4bc580ca01d8ca687f77a2c422d96a961d3376b179bc AS build
ARG WHISPER_VERSION=1.9.5
RUN apt-get update \
 && apt-get install -y --no-install-recommends ca-certificates curl git cmake make g++ \
 && rm -rf /var/lib/apt/lists/*
WORKDIR /src
# Source tarball from GitHub. No ghcr blobs, no model download: the model is a read-only bind mount.
RUN curl -fsSL -o whisper.tar.gz \
      "https://github.com/ggml-org/whisper.cpp/archive/refs/tags/v${WHISPER_VERSION}.tar.gz" \
 && tar -xzf whisper.tar.gz --strip-components=1 \
 && rm whisper.tar.gz
# Static project libs (BUILD_SHARED_LIBS=OFF) so the runtime stage needs no libwhisper/libggml copies;
# only whisper-server + whisper-cli are targeted, so the other examples are configured but never built.
RUN cmake -B build \
      -DCMAKE_BUILD_TYPE=Release \
      -DBUILD_SHARED_LIBS=OFF \
      -DWHISPER_BUILD_SERVER=ON \
      -DWHISPER_BUILD_TESTS=OFF \
      -DWHISPER_BUILD_EXAMPLES=ON \
      -DWHISPER_CURL=OFF \
      -DWHISPER_SDL2=OFF \
      -DWHISPER_COMMON_FFMPEG=OFF \
 && cmake --build build -j"$(nproc)" --target whisper-server whisper-cli \
 && strip build/bin/whisper-server build/bin/whisper-cli

# ---- stage 2: runtime -------------------------------------------------------
FROM debian:bookworm-slim@sha256:734a72b3d6142a71993b4bc580ca01d8ca687f77a2c422d96a961d3376b179bc AS runtime
# libgomp1: OpenMP runtime the CPU backend links. curl: compose healthcheck (`GET /health`) only.
# apt-get upgrade pulls the distro security fixes that a stale slim base ships without.
RUN apt-get update \
 && apt-get install -y --no-install-recommends libgomp1 curl \
 && apt-get upgrade -y \
 && apt-get clean \
 && rm -rf /var/lib/apt/lists/*
COPY --from=build /src/build/bin/whisper-server /usr/local/bin/whisper-server
COPY --from=build /src/build/bin/whisper-cli /usr/local/bin/whisper-cli
RUN useradd -u 10001 -M -s /usr/sbin/nologin app
USER 10001
WORKDIR /models
EXPOSE 9000
ENTRYPOINT ["/usr/local/bin/whisper-server"]
CMD ["--host", "0.0.0.0", "--port", "9000", "--model", "/models/ggml-small.bin"]
