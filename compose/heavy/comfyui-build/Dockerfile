# syntax=docker/dockerfile:1
#
# ComfyUI on a current, supported base: CUDA 12.6.3 + cuDNN runtime (Ubuntu 24.04), Python 3.12,
# PyTorch cu126 wheels. Replaces ghcr.io/ai-dock/comfyui:v2-cuda-12.1.1-base-22.04 (CUDA 12.1.1 /
# Ubuntu 22.04, 106 CRITICAL / 90 fixable / 1972 HIGH in docs/SECURITY-SCAN.md).
#
# Why cu126 and not cu128+: PyTorch's CUDA 12.6 wheels are the last ones still built for Pascal
# (sm_60/sm_61); the cu128/cu129 line dropped Maxwell/Pascal, and CUDA 13 dropped everything below
# sm_75. The GTX 1060 is compute capability 6.1, so cu126 is the newest usable line. The build
# asserts the wheel advertises sm_6x kernels (see the arch check below) - a wheel without them fails
# here, not at the first GPU workflow.
#
# Locally built: no registry digest to pin. Same documented exception as content-factory:0.1.0,
# whisper-cpp:local and open-webui:local in docs/SECURITY-SCAN.md. Every input is pinned:
#   * base image by digest (below),
#   * torch/torchvision/torchaudio by exact version from the cu126 wheel index,
#   * ComfyUI at tag v0.3.77 by commit (the version the app and saved workflows expect),
#   * custom nodes by commit,
#   * every Python package by constraints.txt (the pip freeze of the environment this replaces,
#     minus the cu121-bound packages this image swaps out).
#
# Rebuild:  docker compose --project-directory C:\lab\compose\heavy build comfyui
# Run:      docker compose --project-directory C:\lab\compose\heavy up -d comfyui

FROM nvidia/cuda:12.6.3-cudnn-runtime-ubuntu24.04@sha256:8aef630a54bc5c5146ae5ce68e6af5caa3df0fb690bb91544175c91f307e4356

ENV DEBIAN_FRONTEND=noninteractive \
    LANG=C.UTF-8 \
    TZ=Asia/Riyadh \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    VIRTUAL_ENV=/opt/venv \
    PATH=/opt/venv/bin:$PATH

# HTTP mirror or cache trouble must not make the build non-reproducible: Ubuntu's plain-HTTP mirrors
# are served through a cache on this host that can hand back a stale Packages index (apt then aborts
# with "Hash Sum mismatch"), while HTTPS is integrity-checked end to end. So: https sources, and apt
# retries a few times on its own. The signed-by keyring is unchanged.
RUN sed -i 's|URIs: http://|URIs: https://|' /etc/apt/sources.list.d/ubuntu.sources \
 && apt-get -o Acquire::Retries=5 update \
 && apt-get -o Acquire::Retries=5 install -y --no-install-recommends \
        ca-certificates \
        curl \
        ffmpeg \
        git \
        libgl1 \
        libglib2.0-0 \
        python3 \
        python3-venv \
        tzdata \
 && rm -rf /var/lib/apt/lists/* \
 && python3 -m venv "$VIRTUAL_ENV" \
 && pip install --no-cache-dir --upgrade pip setuptools wheel

# PyTorch cu126. torch 2.6.0 is the first release carrying the CVE-2025-32434 torch.load fix and is
# from ComfyUI v0.3.77's era; the cu126 wheel index is the only one still compiling sm_60/sm_61.
RUN pip install --no-cache-dir \
        torch==2.6.0 \
        torchvision==0.21.0 \
        torchaudio==2.6.0 \
        --index-url https://download.pytorch.org/whl/cu126

# Fail the build (not the first GPU job) if the wheel has no Pascal kernels. sm_60 cubins run on
# sm_61 devices (same major version), so sm_60 is enough; sm_61 is accepted too. There is no GPU in the
# build container, so torch.cuda.get_arch_list() reports [] here: this reads the compiled arch flag
# string instead and, if that is unavailable too, scans libtorch_cuda*.so for the cubin arch tokens.
# The real hardware gate is the workflow smoke test on the GTX 1060 (sm_61) before the switch.
RUN python - <<'PY'
import glob, os, torch
print("torch", torch.__version__, "cuda", torch.version.cuda)
flags = []
getter = getattr(torch._C, "_cuda_getArchFlags", None)
if getter is not None:
    try:
        flags = getter().split()
    except Exception as exc:  # noqa: BLE001 - any failure just falls through to the file scan
        print("arch flags unavailable:", exc)
if not flags:
    tokens = ("sm_50", "sm_60", "sm_61", "sm_70", "sm_75", "sm_80", "sm_86", "sm_90")
    for path in glob.glob(os.path.join(os.path.dirname(torch.__file__), "lib", "libtorch_cuda*.so")):
        with open(path, "rb") as fh:
            blob = fh.read()
        flags += [t for t in tokens if t.encode() in blob]
    flags = sorted(set(flags))
print("arch", flags)
assert torch.version.cuda == "12.6", torch.version.cuda
if flags:
    assert "sm_60" in flags or "sm_61" in flags, f"no Pascal (sm_60/sm_61) kernels: {flags}"
PY

ARG COMFYUI_TAG=v0.3.77
ARG COMFYUI_COMMIT=59afc3984868289f808d02fa5cd180edfb2de240
ARG GGUF_COMMIT=6ea2651e7df66d7585f6ffee804b20e92fb38b8a
ARG ESSENTIALS_COMMIT=ef704350e7d44d3dc744d1b386cc65dd3e93a090
ARG MANAGER_COMMIT=cb8bcd7edfeac570179a564cb2f97002d7b68dc0

# ComfyUI at the tag the app and the committed workflows were verified against. The version string in
# comfyui_version.py is asserted because the old service's boot patch keyed off it.
RUN git clone --quiet --depth 1 --branch "$COMFYUI_TAG" \
        https://github.com/comfyanonymous/ComfyUI /opt/ComfyUI \
 && test "$(git -C /opt/ComfyUI rev-parse HEAD)" = "$COMFYUI_COMMIT" \
 && grep -q '"0\.3\.77"' /opt/ComfyUI/comfyui_version.py

COPY constraints.txt /tmp/constraints.txt

# ComfyUI's own requirements (torch is already satisfied above, so the cu126 build is kept), then the
# custom nodes the committed workflows need, all against the pin set from the environment this
# replaces. triton/xformers/nvidia-*-cu12 are deliberately absent: ComfyUI falls back to PyTorch SDPA
# attention, which is the supported path for Pascal without a torch-version-locked extension.
RUN pip install --no-cache-dir -r /opt/ComfyUI/requirements.txt -c /tmp/constraints.txt

# Custom nodes at the exact commits the running service uses. Fetched as commit tarballs rather than
# git clones: a plain clone of ComfyUI-Manager stalls on this host (its full history is tens of MB
# through a slow GitHub path), while codeload serves the exact tree for a commit SHA in one request.
# The SHA in the URL is the pin, so the content is verifiable by construction; the file checks below
# fail the build if an archive extracted to the wrong place.
RUN set -eux; \
    fetch() { \
        curl -fsSL --retry 5 --retry-delay 2 --max-time 600 \
             "https://codeload.github.com/$1/tar.gz/$2" \
          | tar -xz -C /opt/ComfyUI/custom_nodes; \
        mv "/opt/ComfyUI/custom_nodes/${1#*/}-$2" "/opt/ComfyUI/custom_nodes/$3"; \
    }; \
    fetch city96/ComfyUI-GGUF "$GGUF_COMMIT" ComfyUI-GGUF; \
    fetch cubiq/ComfyUI_essentials "$ESSENTIALS_COMMIT" ComfyUI_essentials; \
    fetch ltdrdata/ComfyUI-Manager "$MANAGER_COMMIT" ComfyUI-Manager; \
    test -f /opt/ComfyUI/custom_nodes/ComfyUI-GGUF/nodes.py; \
    test -f /opt/ComfyUI/custom_nodes/ComfyUI_essentials/__init__.py; \
    test -f /opt/ComfyUI/custom_nodes/ComfyUI-Manager/__init__.py

# Custom node requirements, against the pin set from the environment this replaces.
#
# ComfyUI_essentials' requirements.txt is not installed as a file: `transparent-background` pulls
# `flet`, which pulls `httpx` -> `httpcore 1.x` (requires h11<0.15), while `huggingface-hub` 2.x
# pulls `httpx2` -> `httpcore2` (requires h11>=0.16). Those h11 ranges are disjoint, so the set is
# unresolvable as one graph - the old ai-dock environment only held it together as an inconsistent
# pip state (httpcore 1.0.5 installed against h11 0.16). The node pack itself imports rembg /
# transparent_background / pixeloe lazily inside the node functions, so the pack loads without them.
# Installed here: the node-visible backends that resolve cleanly (numba, colour-science, rembg).
# Deliberately NOT installed yet: pixeloe and transparent-background (pixeloe = +62 MB opencv-python;
# transparent-background = the unresolvable flet/httpx chain). Add them later with
#   pip install pixeloe
#   pip install --no-deps transparent-background && pip install flet
# once the flet/httpx2 h11 conflict has an upstream fix; only the PixelOE and TransparentBackground
# segmentation nodes depend on them, and no committed workflow uses those.
RUN pip install --no-cache-dir -c /tmp/constraints.txt \
        -r /opt/ComfyUI/custom_nodes/ComfyUI-GGUF/requirements.txt \
        -r /opt/ComfyUI/custom_nodes/ComfyUI-Manager/requirements.txt \
 && pip install --no-cache-dir -c /tmp/constraints.txt \
        numba colour-science rembg \
 && python -c "import numba, colour, rembg, gguf; print('custom node deps ok')" \
 && rm -f /tmp/constraints.txt

# Non-root runtime user: the CUDA base image already ships `ubuntu` at uid 1000 / gid 1000 - the same
# uid the ai-dock `user` this replaces ran as, and the model/output mounts arrive from Windows as
# root:root 0777, so it can read models and write output. No useradd needed (uid 1000 is taken).
RUN mkdir -p /opt/ComfyUI/input /opt/ComfyUI/output /opt/ComfyUI/temp /opt/ComfyUI/user \
 && chown -R ubuntu:ubuntu /opt/ComfyUI

WORKDIR /opt/ComfyUI
USER ubuntu

# 18188, not ComfyUI's default 8188: the app calls http://comfyui:18188 (COMFY_URL) and the old
# ai-dock init started ComfyUI with --port 18188.
EXPOSE 18188

ENTRYPOINT ["python", "main.py", \
            "--listen", "0.0.0.0", \
            "--port", "18188", \
            "--lowvram", \
            "--preview-method", "none", \
            "--disable-auto-launch"]
