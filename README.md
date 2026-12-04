# Lab — self-hosted AI content factory

Windows 11 desktop, Docker Compose, Tailscale-only ingress, every site behind Caddy on `*.lab.internal`.
Rules: [`AGENTS.md`](AGENTS.md). How-to: [`docs/RUNBOOK.md`](docs/RUNBOOK.md). Everything runs through
`C:\lab\lab.ps1` (`lab.ps1 help`).

## State (2026-12-05 — re-verify with `lab.ps1 test`)

- 17 containers in one project `lab` (groups `core`, `work`, `apps`), none parked; only Caddy publishes ports.
  `wasil-*` and `turbostarter-*` on the same engine are separate projects, not part of the lab.
- 9 Caddy sites; 3 host tasks (`lab-dns`, `lab-tick` every 5 min, `lab-nightly` 03:00).
- Publishing LIVE: Postiz (LinkedIn, X, Facebook), Buffer (Instagram), Telegram handoff (reels, media);
  human approval at `/review`; autopilot off per brand. Routing table: `AGENTS.md`.
- Paid keys locked in the encrypted archive (no budget gate yet).
- Dropped 2026-11-26: ComfyUI, Twenty, Umami, changedetection, Phoenix (data in `D:\lab-data\archive`).
  ComfyUI lanes return by setting `COMFY_URL` to any ComfyUI.
- CVE counts: run `lab.ps1 scan` (not kept in prose).

## Services

| Service | URL | Note |
|---|---|---|
| landing | https://lab.internal | links to every service |
| Uptime Kuma | https://kuma.lab.internal | 302 login |
| Vaultwarden | https://vault.lab.internal | `/admin` gated |
| n8n | https://n8n.lab.internal | 401 Caddy auth; `/webhook/*` uses `x-verify-key` |
| LiteLLM | https://llm.lab.internal | 401 Caddy auth |
| content-factory | https://factory.lab.internal | 401 API key; web app `/app/`, review `/review` |
| SearXNG | https://search.lab.internal | private search |
| open-webui | https://chat.lab.internal | local build `open-webui:local` |
| Postiz | https://postiz.lab.internal | own login; setup in `docs/RUNBOOK.md` → Postiz |
| internal only | `postgres` `redis` `garage:3900` `ollama:11434` `browserless:3000` `tts:8880` `whisper-asr:9000` | by container name |

Projects: `core` caddy, postgres (+pgvector), redis, uptime-kuma, vaultwarden, garage · `work` n8n,
litellm, ollama, browserless · `apps` content-factory, open-webui, searxng, tts (Kokoro), whisper-asr, postiz (+ its internal postiz-temporal).

## Layout

| Path | Holds |
|---|---|
| `lab.ps1` | the CLI |
| `compose/compose.yaml` | the one project `lab`: includes `core/`, `work/` and each `apps/<name>/` (copy `_template`) |
| `docs/` | `RUNBOOK.md` how-to · `decisions/` dated plans and decisions |
| `config/` | Caddy, Postgres init, LiteLLM, agent toolchain, `lab-tier.json` (parked services) |
| `apps/` | content-factory, factory-web, n8n workflows (`apps/verify/workflow-*.json`) |
| `scripts/` | one file per job behind `lab.ps1`; `scripts/admin/` needs elevation |
| `D:\lab-data` | models, media, objects, backups, exports, reports — never in git |

## Use

```powershell
C:\lab\lab.ps1 status         # containers + RAM
C:\lab\lab.ps1 up apps        # lint, then start (core | work | apps | <tenant> | all)
C:\lab\lab.ps1 test           # change gate
C:\lab\lab.ps1 stop apps      # emergency stop, then: lab.ps1 stop work
```

TLS: trust `D:\lab-data\exports\root.crt` per user (`Cert:\CurrentUser\Root`), or `curl --resolve`.
Never on phones.

## Open work

Track issues and dependencies on the [AI Social Studio project board](https://github.com/users/xb3sox/projects/18).

- **First-run UI (user):** open-webui admin account; n8n MFA.
- **Hardening:** rebuild open-webui for its fixable CVEs (`lab.ps1 scan`).
- **Assembly lane (Remotion):** needs Node in the content-factory image — decide at next rebuild.
