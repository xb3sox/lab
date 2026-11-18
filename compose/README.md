# compose — one directory = one stack = one compose project

13 stacks, 13 projects, 25 containers. `docker ps` grouping is the project label, so the names below are
what you see. `pwsh -File ..\scripts\stack.ps1 list` prints this same inventory without Docker running;
`status` prints live containers, `audit` prints drift.

| tier | dir | project | services | reachable at |
|---|---|---|---|---|
| core | `core/` | core | caddy, postgres, redis, uptime-kuma, vaultwarden, garage | `lab/vault/kuma.lab.internal` (edge for everything) |
| work | `work/` | work | ollama, litellm, browserless, n8n | `n8n.lab.internal`, `llm.lab.internal` |
| heavy | `heavy/` | heavy | comfyui | `comfy.lab.internal` (GPU, on demand) |
| app | `apps/changedetection/` | changedetection | changedetection | `watch.lab.internal` |
| app | `apps/content-factory/` | content-factory | content-factory | `factory.lab.internal` |
| app | `apps/open-webui/` | open-webui | open-webui | `chat.lab.internal` |
| app | `apps/phoenix/` | phoenix | phoenix | internal only, `http://phoenix:6006` |
| app | `apps/postiz/` | postiz | postiz, temporal | `postiz.lab.internal` |
| app | `apps/searxng/` | searxng | searxng | `search.lab.internal` |
| app | `apps/tts/` | tts | tts | internal only |
| app | `apps/twenty/` | twenty | twenty, twenty-worker | `twenty.lab.internal` |
| app | `apps/umami/` | umami | umami | `stats.lab.internal` |
| app | `apps/whisper/` | whisper | whisper-asr | internal only |

## Rules (each one exists because breaking it loses data or access)

1. **One project per stack, never one umbrella compose.** Merging projects renames volumes
   (`core_pgdata` → `lab_pgdata`) and silently orphans every database. Cross-stack talk is by network
   name (`postgres:5432`), not by compose `depends_on`.
2. **Only Caddy publishes ports** (`127.0.0.1:80/443`, `100.83.176.115:443`). Every other service uses
   `expose:`. Enforced by `scripts/lint.ps1`.
3. **Every service inherits an `x-hard` anchor**: `restart: unless-stopped`, `cap_drop: [ALL]`,
   `no-new-privileges`, `json-file 10m x3`, DNS `1.1.1.1`. New service = `<<: *hard`.
4. **Images are digest-pinned** (`tag@sha256`). Only three local builds: `content-factory:0.1.0`,
   `whisper-cpp:local`, `open-webui:local`.
5. **Data never lives in the repo.** Host paths are absolute (`D:/lab-data/...`) or named volumes.
6. **New stack**: copy `apps/_template/`, set `name: <stack>`, join `core_edge`, add a Caddy site +
   `hosts-admin.ps1` entry if it needs a URL, then `stack.ps1 up <stack>` (lint gate runs first).

Start/stop: `stack.ps1 up|down <stack>`, `up all`, `status`, `audit`, `list`. Only `core` starts at login;
everything else comes back by itself after a Docker restart because of rule 3, so stop what you do not
want running (`stack.ps1 down heavy`).
