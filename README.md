# Lab — minimal self-hosted platform

Windows 11 desktop, Docker Compose, Tailscale-only ingress, every site behind Caddy on `*.lab.internal`.
Rules: [`AGENTS.md`](AGENTS.md). How-to: [`docs/RUNBOOK.md`](docs/RUNBOOK.md). Everything runs through
`C:\lab\lab.ps1` (`lab.ps1 help`).

## State (2026-12-05 — re-verify with `lab.ps1 test`)

- 10 containers in one project `lab` (groups `core`, `work`, `apps`), none parked; only Caddy publishes ports.
  `wasil-*` and `turbostarter-*` on the same engine are separate projects, not part of the lab.
- 7 Caddy sites; 3 host tasks (`lab-dns`, `lab-tick` every 5 min, `lab-nightly` 03:00).
- Publishing: Postiz only, nothing automated yet. Every post needs the owner's yes.
- Paid keys locked in the encrypted archive (no budget gate yet).
- Removed 2026-12-05 (minimal lab): content-factory (CreatorOS), open-webui, tts, whisper, garage, ollama,
  browserless, Buffer. Data in `D:\lab-data\archive`; code at git tag `creatoros-final`.
- CVE counts: run `lab.ps1 scan` (not kept in prose).

## Services

| Service | URL | Note |
|---|---|---|
| landing | https://lab.internal | links to every service |
| Uptime Kuma | https://kuma.lab.internal | 302 login |
| Vaultwarden | https://vault.lab.internal | `/admin` gated |
| n8n | https://n8n.lab.internal | 401 Caddy auth; `/webhook/*` checks its own key |
| LiteLLM | https://llm.lab.internal | 401 Caddy auth; free cloud models (z.ai, Groq, OpenRouter, Gemini) |
| SearXNG | https://search.lab.internal | private search |
| Postiz | https://postiz.lab.internal | own login; setup in `docs/RUNBOOK.md` → Postiz |
| internal only | `postgres` `redis` `postiz-temporal` | by container name |

Projects: `core` caddy, postgres (+pgvector), redis, uptime-kuma, vaultwarden · `work` litellm, n8n ·
`apps` searxng, postiz (+ its internal postiz-temporal).

## Layout

| Path | Holds |
|---|---|
| `lab.ps1` | the CLI |
| `compose/compose.yaml` | the one project `lab`: includes `core/`, `work/` and each `apps/<name>/` (copy `_template`) |
| `config/` | Caddy, Postgres init, LiteLLM, agent toolchain, brand files, `lab-tier.json` (parked services) |
| `apps/n8n/` | n8n workflows as code |
| `scripts/` | one file per job behind `lab.ps1`; `scripts/admin/` needs elevation |
| `docs/` | `RUNBOOK.md` how-to · `decisions/` dated plans and decisions |
| `D:\lab-data` | backups, exports, reports, archive — never in git |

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

- **Owner:** Meta developer app + R2 keys (Instagram via Postiz); n8n MFA; re-run `scripts\admin\hosts-admin.ps1`
  to drop the `factory` and `chat` names.
- **Next:** n8n content workflows that create Postiz drafts (templates listed in the 2026-12-05 decisions).
