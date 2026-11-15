# Architecture — general-purpose self-hosted platform

Windows 11 Pro · i7-8700K · 32 GB · GTX 1060 6 GB · 1 TB SATA SSD
Shared with daily desktop use. Docker is a guest, capped at 20 GB / 10 vCPU.

Paths: repo `C:\lab` · data `D:\lab-data` (`models` `media` `backups` `exports`).

Not a content-factory server. A shared platform where any app — business tool,
personal project, AI app, content factory — is one tenant.

## Layers

```
Tailscale (100.83.176.115) ──┐
LAN ──────────────────────────┴─▶ Caddy  127.0.0.1:443  (tls internal, *.lab.internal)
                                      │ edge
   ┌──────────┬──────────┬───────────┼────────────┬──────────┐
  n8n      LiteLLM    <tenant app>  Uptime Kuma  Vaultwarden
   └──────────┴──────────┴───────────┴────────────┘
                      │ data (internal: true)
              Postgres · Redis
                      │
        GPU lane: Ollama XOR ComfyUI (never both)
```

## Modes — the core mechanism for a shared PC

| Mode | Profile | Contents | RAM |
|---|---|---|---|
| core | always | Caddy, Postgres, Redis, Uptime Kuma, Vaultwarden | ~0.4 GB actual |
| work | on demand | n8n, LiteLLM, Ollama, tenant apps | +3 GB |
| heavy | on demand, GPU | ComfyUI | +3–8 GB |

Separate compose files per stack, driven by `scripts/stack.ps1 up core|work|heavy`.
Only `core` auto-starts at login. Work and heavy never auto-start: they take RAM
and the GPU away from whatever the human is doing.

## Tenant model

Every app, regardless of purpose, gets:

```
compose/apps/<name>/compose.yaml   own file, own .env, own volume
DB      database <name>, role <name>, no cross-grants
Host    <name>.lab.internal via Caddy
Net     edge + data, expose only, never ports:
```

Template: `compose/apps/_template/`. One Postgres container serves all tenants.

## Storage split

| Data | Where | Why |
|---|---|---|
| Postgres, Redis, n8n volumes | Docker VHD on C: (`docker_data.vhdx`, 64 GB cap) | Random IO must stay on native ext4 |
| Model weights, ComfyUI output | bind `D:\lab-data\models`, `\media` | Sequential reads only, tolerates drvfs |
| Backups | bind `D:\lab-data\backups` | Grows forever, must not sit on C: |

C: free ~153 GB · D: free ~512 GB (measured 2026-11-15) · both on the **same** SATA SSD, so this is
capacity separation, not redundancy.

## Isolation

- Independent stacks, independent lifecycle.
- `data` network is `internal: true`; databases unreachable from `edge`.
- No container mounts the Docker socket. `cap_drop: ALL`, `no-new-privileges`.
- Admin UIs loopback/Tailscale only, never `0.0.0.0`.

## Resource budget (20 GB cap)

| Group | Steady | Peak |
|---|---|---|
| Docker + WSL overhead | 2.0 GB | 2.5 |
| Caddy + Kuma + Redis + Vaultwarden | 0.25 | 0.4 |
| Postgres | 0.1 | 0.3 |
| n8n | 0.9 | 1.5 |
| LiteLLM + Ollama | 0.9 | 1.5 |
| Tenant apps (2) | 0.8 | 1.2 |
| **core + work** | **~6.4 GB** | **~11 GB** |
| heavy add-ons | +3–8 | +8 |

Windows keeps ~10 GB. Deferred: Metabase (+2 GB), Langfuse (+6 GB, ClickHouse on SATA).

## Object storage

Garage v2 single node. S3 API at `garage:3900`, region `garage`, bucket `apps`.
Capacity 200 GB (layout v2), data on `D:\lab-data\objects`. Key/secret: `docker exec garage /garage key info --show-secret app-key`.

## Heavy stack

ComfyUI (ai-dock base) upgraded at container start to v0.3.77 + ComfyUI-GGUF node. Port 18188.
Engines: SDXL Lightning (36-56 s) and Z-Image Turbo 6B Q4_K_M (~3 min, much higher quality).
Encoder qwen_3_4b (7.5 GB) is CPU-offloaded on 6 GB VRAM; that is the speed cost.
Checkpoint: RealVisXL V5.0 Lightning fp16 (SDXL, openrail++), 5 steps, dpmpp_sde+sgm_uniform, cfg 1.5.
Measured 768x768: 38 s warm, 93 s cold. Models mount at `/opt/ComfyUI/models`.
RealVisXL V5.0 Lightning installed; generates in ~38 s warm (768px).

## Local models (Ollama 0.40.16, CUDA compute 6.1 kept)

| LiteLLM alias | Ollama tag | Size | VRAM | Use |
|---|---|---|---|---|
| `local` | `qwen3.5:4b` | 3.1 GB | ~4.8 GB | Best quality. **Thinking model** — needs large `max_tokens` or content comes back empty |
| `local-fast` | `qwen3:4b-instruct-2507-q4_K_M` | 2.5 GB | ~4.3 GB | No hidden reasoning, native tool calls (~25 tok/s). Use for n8n |
| `local-tiny` | `qwen2.5:0.5b` | 400 MB | <1 GB | Smoke tests, routing, classification |

Rules: one model loaded at a time (`OLLAMA_MAX_LOADED_MODELS=1`), 5 min keep-alive,
context 4096. Tool calling verified on `local-fast`.

## GPU policy

GTX 1060, ~5 GB usable after desktop. CC 6.1 — supported by Ollama, dropped from
CUDA 13 offline compilation; 580 LTS driver carries it to ~2028. Pin image tags.

- Ollama: 3B–7B Q4, ctx ≤4096, `NUM_PARALLEL=1`, `KEEP_ALIVE=5m`.
- ComfyUI: on demand, `--lowvram`, SD1.5/SDXL only. Flux not viable.
- One GPU workload at a time. n8n queues jobs.

## Backups (local only, chosen)

| Layer | Target | Frequency | Status |
|---|---|---|---|
| `pg_dumpall` + volume tars | `D:\lab-data\backups\staging` | nightly 03:00 (`lab-backup` task) | **working** |
| restic repo (encrypted) | external USB 2 TB | nightly | not built |
| rotated copy | second USB, off-site | weekly | not built |
| restore test | fresh Postgres 17 container + last dump | quarterly | **PASSED 2026-11-14** (n8n db recreated, row counts matched) |

Same physical disk as the data, so this survives corruption and mistakes, **not** disk
failure or theft. RPO 24 h · RTO 2–4 h.

## Decisions

| Topic | Decision |
|---|---|
| Scope | General-purpose platform; content factory is one tenant, phase 5 |
| TLS | Caddy `tls internal`, `*.lab.internal`, root CA per device |
| Remote access | Tailscale only, no port-forwarding, no UPnP |
| RDP | **Enabled.** LAN + Tailscale, used daily via Windows App. No port forwarding, so not internet-reachable |
| Cloud AI | DeepSeek + Gemini via LiteLLM, Ollama as cheap tier |
| Cloud media UI | Open-Generative-AI skipped — self-hosted mode is a Muapi cloud frontend |
| Skipped services | k8s, Portainer, Watchtower, Vault, Immich, Jellyfin, Home Assistant, Prometheus/Grafana |
