# Architecture

## Layers

```
Tailscale (100.83.176.115) ──┐
LAN ──────────────────────────┴─▶ Caddy  127.0.0.1:443  (tls internal, *.lab.internal)
                                      │ edge net
        ┌──────────┬──────────┬───────┴───┬────────────┐
       n8n      LiteLLM    FastAPI    Next.js     Uptime Kuma
        └──────────┴──────────┴───────────┘
                      │ data net (internal: true)
              Postgres · Redis · MinIO
                      │
        GPU lane: Ollama XOR ComfyUI (never both)
```

## Isolation

- Four compose stacks, independent lifecycle: `platform`, `ai`, `automation`, `apps/*`.
- One Postgres container. One database + one role per app. No cross-app grants.
- `data` network is `internal: true`; databases are unreachable from `edge`.
- No container mounts the Docker socket.

## Resource budget (WSL capped 20 GB / 10 vCPU)

| Group | Steady | Peak |
|---|---|---|
| Docker + WSL overhead | 2.0 GB | 2.5 |
| Caddy + Uptime Kuma + Redis | 0.4 | 0.5 |
| Postgres + MinIO | 1.2 | 1.8 |
| n8n | 0.9 | 1.5 |
| LiteLLM + Ollama | 0.9 | 1.5 |
| ComfyUI (on demand) | 0 | 3.5 |
| 2 apps | 0.8 | 1.2 |
| **Core total** | **6.2 GB** | **11 GB** |

Deferred and why: **Langfuse** +6 GB and ClickHouse on SATA SSD; **Metabase** +2 GB JVM.
Adding both pushes the peak past 20 GB. Revisit at Phase 7.

## GPU policy

GTX 1060, ~5 GB usable after desktop. Compute capability 6.1 — supported by Ollama but
dropped from CUDA 13 offline compilation; the 580 LTS driver branch carries it to ~2028.
Pin image tags, test upgrades.

- Ollama: 3B–7B Q4, context ≤4096, `OLLAMA_NUM_PARALLEL=1`, `OLLAMA_KEEP_ALIVE=5m`.
- ComfyUI: started on demand only, `--lowvram`. SD1.5/SDXL. Flux not viable.
- Never run both. n8n queues GPU jobs.

## Backups (local only, chosen)

| Layer | Target | Frequency |
|---|---|---|
| `pg_dumpall` + volume tars | `D:\Backups\staging` | nightly 03:00 |
| restic repo (encrypted) | external USB 2 TB | nightly |
| rotated copy | second USB drive, stored off-site | weekly |
| `restic check` + restore test | — | weekly / quarterly |

RPO 24 h · RTO 2–4 h. Accepted risk: no cloud copy, so fire/theft loses all copies.

## Decisions

| Topic | Decision |
|---|---|
| TLS | Caddy `tls internal`, `*.lab.internal`, root CA installed per device |
| Remote access | Tailscale only. No port-forwarding, no UPnP. Webhooks via Tailscale Funnel later |
| RDP | Tailscale CGNAT range only |
| Cloud AI | DeepSeek + Gemini via LiteLLM; local Ollama as cheap tier |
| Cloud media UI | Open-Generative-AI skipped — its "self-hosted" mode is a Muapi cloud frontend |
