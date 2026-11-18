# APP-TTS — Kokoro TTS service (`compose/apps/tts`)

Internal-only voice service for content-factory. Serves Kokoro-82M through
[SpeakCrate](https://github.com/hwdsl2/speakcrate) (`hwdsl2/kokoro-server`), an OpenAI-compatible
`POST /v1/audio/speech`. No Caddy vhost: the only consumer is the render job inside `content-factory`,
which reaches it by container name on `core_edge`.

| Item | Value |
|---|---|
| Compose project | `tts` (`C:\lab\compose\apps\tts`) |
| Image | `hwdsl2/kokoro-server@sha256:f4d8160cabfa88c2d1cc61d962e22e69fbb507ad324e4c0ed32336e327b21d2e` |
| Digest source | `docker image inspect --format '{{index .RepoDigests 0}}' hwdsl2/kokoro-server:latest` |
| Size | 2,037,479,479 B on disk (2.04 GB); 676,766,577 B compressed pull (645 MB, 11 layers, linux/amd64) |
| Container | `tts` (healthcheck-enabled) |
| Network | `core_edge` only (external `core_edge`); resolves as `tts` |
| Ports | `expose: ["8880"]` only — nothing published (`docker port tts` is empty) |
| Peer URL | `http://tts:8880` (from `content-factory` and any other `core_edge` member) |
| Health | `GET /health` → `{"status":"ok","engine":"kokoro"}` |
| API docs | `GET /docs` (FastAPI Swagger UI, internal only) |
| Model cache | named volume `tts_ttsdata` → `/var/lib/kokoro` (313 MB after first start) |
| RAM | 1.44–1.49 GiB after model load (contains the PyTorch runtime); upstream minimum ~1.5 GB |
| Voices | 54 across 9 languages (`GET /v1/voices`); default `af_heart`; OpenAI aliases (`alloy`, `nova`, …) |
| Hardening | `cap_drop: [ALL]`, `no-new-privileges`, `dns: [1.1.1.1, 8.8.8.8]`, json-file `10m`/`3`, no Docker socket, `TZ: Asia/Riyadh` |
| Healthcheck | `python -c "urllib.request.urlopen('http://127.0.0.1:8880/health')"` every 30 s, timeout 10 s, retries 3, `start_period: 180s` |

## Why CPU

Kokoro-82M is an 82M-parameter model (~313 MB cache) and runs comfortably on CPU: measured **RTF 0.37**
(2.17 s wall for 5.85 s of 24 kHz audio) on the i7-8700K. The 6 GB GTX 1060 stays with ComfyUI on the
GPU-serialized `heavy` stack; the `:cuda` tag is 4.33 GB compressed vs 645 MB here and would put TTS in
the GPU queue. CPU also keeps the container off `core_gpu`.

The image declares `/var/lib/kokoro` (not `/data`), so the named volume mounts there. It is a model cache
only: not backed up (`scripts/backup.ps1` untouched), it re-downloads on demand.

## Auth

Default in this stack: **auth disabled**, because the service is internal-only on the trusted lab network
and never published. `KOKORO_API_KEY` is passed as `${KOKORO_API_KEY:-}` (explicitly empty), which the
image documents as the way to turn off the Bearer token it would otherwise auto-generate for a fresh
persistent volume. Verified inside the container: `/var/lib/kokoro/.auth_enabled` is `0`, and a request
with no `Authorization` header returns 200.

To enable auth later:

1. Generate a key and put `KOKORO_API_KEY=<value>` in `C:\lab\compose\apps\tts\.env` (gitignored — never
   commit it; ACL-lock the file: `icacls <path> /inheritance:r /grant:r "BUILTIN\Administrators:(F)" "NT AUTHORITY\SYSTEM:(F)" "$env:USERNAME:(F)"`).
2. `docker compose --project-directory C:\lab\compose\apps up -d tts` (env changes recreate the container).
3. Put the same value as `TTS_API_KEY` in `C:\lab\compose\apps\content-factory\.env` and restart
   `content-factory`; the render client sends `Authorization: Bearer $TTS_API_KEY`.

Env names only (never values): `KOKORO_VOICE`, `KOKORO_API_KEY`, `KOKORO_DISABLE_USAGE_COUNTS` (set to
`1`, stops the image's anonymous GitHub download-count ping) on `tts`; `TTS_URL`, `TTS_VOICE`,
`TTS_API_KEY` on `content-factory` (already declared there as
`TTS_URL=${TTS_URL:-http://tts:8880}`, `TTS_VOICE=${TTS_VOICE:-af_heart}`, `TTS_API_KEY=${TTS_API_KEY:-}`).

## API

`POST /v1/audio/speech`, body: `model` (`tts-1` | `tts-1-hd` | `kokoro`), `input` (≤ 4096 chars),
`voice` (Kokoro id or OpenAI alias), `response_format` (`mp3` default; `wav`, `flac`, `opus`, `aac`,
`pcm`), `speed` (0.25–4.0), `stream_format` (`audio` | `sse`), `volume_multiplier` (0.1–2.0). Response is
binary audio with the matching `Content-Type`. Also `GET /v1/voices`, `GET /v1/models`, `GET /health`,
`GET /docs`.

## Verified 2026-11-16 (commands and observed output)

Start:

```powershell
docker compose --project-directory C:\lab\compose\apps up -d tts
docker ps --filter name=tts --format '{{.Names}}\t{{.Status}}'
# tts	Up (healthy)    # first start downloads the model (~313 MB) in ~60 s
```

Reachability + a real synthesis **from the content-factory container** (the actual client path):

```powershell
docker exec content-factory python -c "import urllib.request; print(urllib.request.urlopen('http://tts:8880/health',timeout=5).read().decode())"
# {"status":"ok","engine":"kokoro"}

$py = @'
import urllib.request, json
body = json.dumps({"model":"tts-1","input":"The quick brown fox jumps over the lazy dog. This is the lab TTS smoke test.","voice":"af_heart","response_format":"wav"}).encode()
r = urllib.request.urlopen(urllib.request.Request("http://tts:8880/v1/audio/speech", data=body, headers={"Content-Type":"application/json"}), timeout=180)
d = r.read(); print("speech", r.status, r.headers.get("content-type"), len(d), "bytes")
open("/media/tts-smoke.wav","wb").write(d)
'@
$py | docker exec -i content-factory python -
# speech 200 audio/wav 280844 bytes
# saved /media/tts-smoke.wav 280844   (host: D:\lab-data\media\content-factory\tts-smoke.wav, RIFF/WAV, 24 kHz mono 16-bit, 5.85 s)
```

No-Auth check (expected with auth disabled): `GET /v1/models` with no header → 200, lists `tts-1`,
`tts-1-hd`, `kokoro`.

## Uptime Kuma monitor

`scripts/kuma-monitors.cjs` `desired` entry (added 2026-11-16):

```js
{ name: 'tts', type: 'http', url: 'http://tts:8880/health' },
```

Kuma is itself on `core_edge`, so it resolves the container name — verified from inside the Kuma
container (`require('dns').lookup('tts')` → `172.18.0.19`), so no `*.lab.internal` hostname is needed.
Run result: `added tts (id 21) linked to channel 1`, then on the next beat
`beat tts: UP msg=200 - OK` and `all monitored services up` (exit 0).

## Ops

```powershell
docker logs tts                                     # start/readiness lines
docker exec tts kokoro_manage --listvoices          # or GET /v1/voices
docker stats --no-stream tts                        # RAM
# repin after an upstream bump:
docker pull hwdsl2/kokoro-server:latest
docker image inspect --format '{{index .RepoDigests 0}}' hwdsl2/kokoro-server:latest
#   paste into compose.yaml, then:
docker compose --project-directory C:\lab\compose\apps up -d tts
```

Rollback:

```powershell
docker compose --project-directory C:\lab\compose\apps stop tts
```

`down` stops and removes the container and leaves the `tts_ttsdata` model cache (add `-v` to drop it;
the next start re-downloads ~313 MB). While `tts` is down, the content-factory render job fails as
retryable and keeps the content in review — it never produces a silent video.

Follow-up outside this module: add this image/digest to the `docs/SECURITY-SCAN.md` CVE ledger
(`scripts/scan-images.ps1`) next time the ledger is regenerated; the tts stack is not in its 21-image
table yet.
