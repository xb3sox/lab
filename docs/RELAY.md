# WEBRELAY — replaying free consumer AI app APIs

Status: design only, not built. Three-expert review, 2026-11-16.

## Verdict

"Unbreakable" is not achievable for undocumented free consumer APIs. The reachable target is
**never silently wrong**: detect drift in <=15 min, degrade gracefully for <=1 h, and budget
~2 h/week of maintenance. Anything claiming otherwise is selling a demo.

ROI gate: a relay is only worth building where the free quota is large and the session is durable.
Kling (66 credits/day, `passToken` ~21 d) passes. Google AI Studio (DBSC-bound), Suno (1 h JWT,
hCaptcha, ~8 unattended generates before 422) and Ideogram (Cloudflare + ToS bans reverse
engineering) do not — use the paid API or a human-in-the-loop browser there.

## Viability

| App | Auth / storage | Challenge | Refresh | Relay? |
|---|---|---|---|---|
| Kling | cookies + `passToken`/`did`/`userId` | own slider, risk-triggered | `passToken` ~21 d, rotates per use | **Yes** |
| Hailuo | `_token` localStorage + MD5 signing + fingerprint | Cloudflare page | unknown | Maybe — signing drift is the risk |
| Google AI Studio | Google `SID`, `1PSIDTS` (HttpOnly) | Google risk checks | `1PSIDTS` ~600 s, DBSC-bound | No — needs a live browser |
| Ideogram | cookie + Bearer + `user_id` | Cloudflare Turnstile → `cf_clearance` | clearance ~30 min | No — ToS bans reverse engineering, use WaveSpeed at $0.01/img |
| Suno | Clerk `__client` → 1 h JWT | hCaptcha, Turnstile under burst | JWT 1 h | No — token in generate body, ~8 unattended calls then 422 |

## Architecture — a module, not a container

`relay.py` + `adapters/<site>/` inside `apps/content-factory`. That container already has internet
egress (`core_edge`), `browserless` (`core_render`), Postgres (`core_data`) and the
semaphore/timeout/error-mapping patterns to copy. One image rebuild; no new service.

```
adapters/<site>/   __init__.py  probe.py  call.py  parse.py  fixtures/*.har
relay.py           session vault, breaker, ladder, canary, provenance
```

| Concern | Design |
|---|---|
| Fingerprint | `curl_cffi.Session(impersonate="chrome152", default_headers=True, http_version="v2")`; UA/`sec-ch-ua` pinned to the preset, **not** to installed Chrome 157; no header randomization; session resumption on |
| Why not n8n | n8n's HTTP node cannot alter the ClientHello; `n8n-nodes-tls-request` is axios-only. Calls must go through the relay |
| Cookies | one-time human login in a **dedicated profile** (`--user-data-dir`, `--remote-debugging-port`; Chrome 136+ ignores debug flags on the default dir), export via CDP `Storage.getCookies`. ABE (Chrome 127+) makes plain DPAPI unreadable — do not use `browser_cookie3`/`rookiepy`. Firefox is the sanctioned fallback (no ABE) |
| Vault | Postgres table: site, account, cookies, UA, egress IP, expiry, `updated_at`. One row per account, atomic rotation |
| Refresh | replay the site's own refresh (Kling `passToken` rotation), not just cookies. `auth_expired` is a distinct error, never a generic 401 |
| Breaker | per (site, endpoint class), state in Postgres: open after N classified failures, one half-open trial |
| Retries | exponential + full jitter, cap 3, honor `Retry-After`, per-host token bucket. Never retry shape drift or auth failure |
| Ladder | `curl_cffi` primary -> `browserless` **only** on classified challenge (`403`, `cf-mitigated`, challenge HTML). Never on latency/5xx |
| Fallback budget | semaphore + hourly cap on browserless; alert on breach; `HEALTH=true`, read `/pressure` |
| Drift CI | one redacted HAR per endpoint as fixture; assert status + required JSON paths + shape hash (sorted path->type). Drift = build failure |
| Canary | cheapest real call per adapter every 5-15 min -> Uptime Kuma push monitor -> Telegram |
| Nightly | p95 latency, content-length z-score, shape hash, body hash, status mix -> report; record new HAR, diff parser, PR before version bump |
| Provenance | every successful call writes model, prompt, licence, source URL into the existing `assets` table |

## Failure modes

| Failure | Detection | Response |
|---|---|---|
| Cookie/session expiry | canary `auth_expired` | re-mint via browserless, rotate vault, page if repeated |
| JSON shape change | shape hash != fixture | breaker open, adapter blocked, record HAR, PR |
| Cloudflare/soft block | `cf-mitigated`, challenge HTML at 200 | single browserless escalation, cache `cf_clearance`, alert |
| 429 | status + `Retry-After` | token-bucket pause, jitter backoff, degrade read-only |
| 5xx / TLS reset | status mix, latency outliers | bounded retries, then breaker |
| browserless down/full | `/pressure`, 429 | reject fallback, stay on TLS path, Telegram |
| Endpoint removed | canary hard fail, 404/410 | disable adapter, loud incident, manual re-record |
| UA newer than handshake | JA4 diff vs `tls.peet.ws` | pin UA to preset, `curl-cffi update` weekly |

## Non-goals

- Bulk/free-quota accounts, account rotation, or anything that crosses the fraud line.
- Automating client-owned accounts.
- Publishing watermarked or non-commercial free-tier output.
- Replacing the official APIs where a paid reseller is cheaper than the maintenance (Kling via kie at
  $0.07/s is the default; the relay exists for drafts, not delivery).

## Gate for any implementation PR

`node scripts/check.mjs`-equivalent lab gates: `lint.ps1` clean, `selftest.ps1` green, compose
`config --quiet` exits 0, restore drill unchanged, `docs/SECURITY-SCAN.md` updated for the new base
image, Kuma monitor + backup entry + provenance migration in the same PR.
