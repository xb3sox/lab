# compose — 4 projects, 14 compose files

`docker ps` groups by compose project, so this is the whole lab in four rows:

| project | dir | containers | reachable at |
|---|---|---|---|
| **core** | `core/` | caddy, postgres, redis, uptime-kuma, vaultwarden, garage | `lab`, `vault`, `kuma` + Caddy serves every vhost |
| **work** | `work/` | ollama, litellm, browserless, n8n | `n8n`, `llm` |
| **heavy** | `heavy/` | comfyui (GPU) | `comfy` |
| **apps** | `apps/compose.yaml` (includes 10 tenant files) | 12: changedetection, content-factory, open-webui, phoenix, postiz, temporal, searxng, tts, twenty, twenty-worker, umami, whisper-asr | `watch`, `factory`, `chat`, `postiz`, `search`, `twenty`, `stats`; phoenix/tts/whisper internal only |

Tenant files stay separate for review: `apps/<tenant>/compose.yaml`. `apps/compose.yaml` pulls them in
with `include`, which merges them into the single `apps` project. Operate one tenant with
`stack.ps1 up <tenant>` (it scopes the services that file declares) or
`docker compose --project-directory C:\lab\compose\apps up -d <service>`.

Inventory: `stack.ps1 list` (needs no Docker), live: `status`, drift: `audit`.

## Rules (each exists because breaking it loses data or access)

1. **Never add `name:` to a file included by `apps/compose.yaml`.** A project name rename renames its
   volumes (`tts_ttsdata` → `apps_ttsdata`) and silently orphans the data. Same reason there is no
   umbrella project for `core`/`work`/`heavy`: their volumes are `core_pgdata`, `core_redisdata`, …
2. **Only Caddy publishes ports** (`127.0.0.1:80/443`, `100.83.176.115:443`); everything else `expose:`.
   Enforced by `scripts/lint.ps1`.
3. **Every service inherits an `x-hard` anchor**: `restart: unless-stopped`, `cap_drop: [ALL]`,
   `no-new-privileges`, `json-file 10m x3`, DNS `1.1.1.1`. New service = `<<: *hard`.
4. **Images are digest-pinned** (`tag@sha256`); the only local builds are `content-factory:0.1.0`,
   `whisper-cpp:local`, `open-webui:local`.
5. **Data never lives in the repo** — absolute host paths (`D:/lab-data/...`) or named volumes.
6. **Cross-project talk is by network name** (`postgres:5432`), never compose `depends_on`; the shared
   external networks are `core_edge`, `core_data`, `core_gpu`, `core_render`.
7. **New tenant**: copy `apps/_template/`, add one line to `apps/compose.yaml`, join `core_edge`, add a
   Caddy site + `hosts-admin.ps1` entry if it needs a URL.

Start policy: every service is `unless-stopped`, so whatever runs returns after a Docker restart; only
`core` is also started at login. Stop what you do not want holding RAM/GPU: `stack.ps1 down heavy`.
