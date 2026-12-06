# Lab — minimal self-hosted platform

Windows 11 desktop, Docker Compose, Tailscale-only ingress, every site behind Caddy on `*.lab.internal`.
Rules: [`AGENTS.md`](AGENTS.md). How-to: [`docs/RUNBOOK.md`](docs/RUNBOOK.md). Everything runs through
`C:\lab\lab.ps1` (`lab.ps1 help`).

## State (2026-12-06 — re-verify with `lab.ps1 test`)

- 10 containers in one project `lab`, 3 groups (`platform`, `automation`, `publishing`); only Caddy publishes ports.
  `wasil-*` and `turbostarter-*` on the same engine are separate projects, not part of the lab.
- 7 Caddy sites; 3 host tasks (`lab-dns`, `lab-tick` every 5 min, `lab-nightly` 03:00).
- Publishing: Postiz only, nothing automated yet. Every post needs the owner's yes.
- Paid keys locked in the encrypted archive (no budget gate yet).
- Removed 2026-12-05 (minimal lab): content-factory (CreatorOS), open-webui, tts, whisper, garage, ollama,
  browserless, Buffer. Removed 2026-12-06: agent tooling, tenants/sandbox/parking, the `factory` DB, pgvector.
  Data in `D:\lab-data\archive`; code at git tag `creatoros-final`.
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

| Group | Services | Job |
|---|---|---|
| 🧱 `platform` | caddy, postgres, redis, uptime-kuma, vaultwarden | runs everything else (always on) |
| 🤖 `automation` | n8n, litellm, searxng | thinks and does |
| 📣 `publishing` | postiz, postiz-temporal | posts |
| 📱 mobile (host) | Maestro + adb, `mobile/flows/` | Android app automation and tests |

## Layout

| Path | Holds |
|---|---|
| `lab.ps1` | the CLI |
| `compose/` | the one project `lab`: `platform/`, `automation/`, `publishing/` (new app: copy `_template`) |
| `config/` | Caddy, Postgres init, LiteLLM, SearXNG template, brand files |
| `apps/n8n/` | n8n workflows as code |
| `mobile/` | Maestro flows (Android) |
| `scripts/` | one file per job behind `lab.ps1`; `scripts/admin/` needs elevation |
| `docs/RUNBOOK.md` | how-to |
| `D:\lab-data` | backups, exports, reports, archive — never in git |

## Use

Once per machine, add to your PowerShell profile (`notepad $PROFILE`) for the short `lab` command + Tab completion:
`. C:\lab\scripts\lab-shell.ps1`

```powershell
lab check             # lint + test + audit, one line each
lab status            # containers (-Stats adds RAM/CPU)
lab up publishing     # start a group, app or service
lab logs n8n          # follow logs
lab open n8n          # open a site
lab mobile test       # Android flows (lab mobile up first)
lab stop publishing   # emergency stop, then: lab stop automation
```

TLS: trust `D:\lab-data\exports\root.crt` per user (`Cert:\CurrentUser\Root`), or `curl --resolve`.
Never on phones.

## Open work

- **Owner:** Meta developer app + R2 keys (Instagram via Postiz); n8n MFA; re-run `scripts\admin\hosts-admin.ps1`
  to drop the `factory` and `chat` names.
- **Next:** n8n content workflows that create Postiz drafts.
