FROM ghcr.io/ai-dock/comfyui:v2-cuda-12.1.1-base-22.04

USER root

# Z-Image support landed in ComfyUI 0.3.75; 0.3.77 also carries the Pascal fp16 fix.
ARG COMFY_TAG=v0.3.77
RUN git -C /opt/ComfyUI fetch --depth 1 origin tag ${COMFY_TAG} \
 && git -C /opt/ComfyUI checkout ${COMFY_TAG} \
 && /opt/environments/python/comfyui/bin/pip install --no-cache-dir -r /opt/ComfyUI/requirements.txt

# GGUF loaders (not in core)
RUN git clone --depth 1 https://github.com/city96/ComfyUI-GGUF /opt/ComfyUI/custom_nodes/ComfyUI-GGUF \
 && /opt/environments/python/comfyui/bin/pip install --no-cache-dir -r /opt/ComfyUI/custom_nodes/ComfyUI-GGUF/requirements.txt

