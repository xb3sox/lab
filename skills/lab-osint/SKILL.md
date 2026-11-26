---
disable-model-invocation: true
name: lab-osint
description: Username, domain and social-media reconnaissance on this host with one engine per job. Use when a task needs to find accounts behind a username, subdomains or DNS/WHOIS/certificate records for a domain, profile or post metadata from social platforms, or a passive footprint of a lab target before a security test. Covers the exact commands, artifact paths, scope gate and gotchas.
---

# Lab OSINT — one engine per job

Repo `C:\lab`, data `D:\lab-data`. All recon artifacts go to
`D:\lab-data\recon\<target>\<yyyyMMdd-HHmm>\` — **never** into the repo.

## Pick one

| Job | Use | Not |
|---|---|---|
| Domain facts: DNS, MX/SPF/DMARC, WHOIS/RDAP, crt.sh, Wayback, dorks, paste, GitHub | MCP **`openosint`** (passive, 20 tools) | another OSINT aggregator |
| Username across socials (3000+ sites, JSON/CSV) | **`maigret`** | sherlock (subset), blackbird (no license) |
| Social posts, images, per-post metadata | **`gallery-dl`** | a one-off site scraper |
| Video/channel metadata + captions | **`yt-dlp`** | — |
| Subdomains, live-host resolution | **`subfinder`** → **`dnsx`** | sublist3r (dead) |
| Instagram followers/posts | **`instaloader`** | Osintgram (IG-only, ban risk) |
| Static page fetch, anti-bot, no browser | **`scrapling`** | launching a browser for HTML |
| Email → registered accounts | ask first; no engine here (OpenOSINT hides `search_email`) | installing holehe silently |

Missing after a rebuild: `pwsh -File C:\lab\scripts\e2e.ps1 -Verify` reports each CLI as an
optional WARN. Reinstall with the commands at the bottom.

## Rules

1. **Passive first.** Only query third-party sources (DNS, RDAP, crt.sh, the platform itself). Do
   not touch a target host until it is in scope.
2. **Scope gate.** A domain/host must be one of: your own lab asset, a client asset with written
   authorization, or a published bug-bounty scope. Say which one in the report.
3. **One engine per lane.** Do not add sherlock, holehe, SpiderFoot or social-analyzer — they
   duplicate a lane that already has an owner here.
4. **No keys needed.** If a lane wants a key (Shodan, HIBP, Censys, VirusTotal), ask before adding.
5. **Personal data.** Username results are personal data: keep them in `D:\lab-data`, not in the
   repo, and do not republish beyond the task.

## Run

```powershell
$target = 'acme'                                   # or 'johndoe'
$out = "D:\lab-data\recon\$target\$(Get-Date -Format yyyyMMdd-HHmm)"
New-Item -ItemType Directory -Force $out | Out-Null

# usernames -> JSON + CSV
maigret johndoe -J simple -C -fo $out --timeout 20 --no-progressbar

# social media metadata only (no files downloaded)
gallery-dl -s -j "<profile-or-post-url>" > "$out\gallery.json"
yt-dlp -J --skip-download --flat-playlist "<channel-or-video-url>" > "$out\videos.json"

# subdomains -> resolved hosts (two JSONL artifacts)
subfinder -d acme.com -all -silent -oJ | Tee-Object "$out\subdomains.jsonl" | dnsx -silent -json -a -resp > "$out\resolved.jsonl"

# instagram profile metadata only
instaloader --no-pictures --no-videos --count 0 "<instagram-profile>"

# any static page -> markdown, no browser (.html / .md / .txt by extension)
scrapling extract get "<url>" "$out\page.md"
```

Domain questions belong to the **MCP `openosint`** tools, not the shell — one call answers DNS +
RDAP + certs + dorks in a shape the agent can cite.

`gallery-dl` and `yt-dlp` often need a logged-in browser for X/IG/FB:

```powershell
gallery-dl --cookies-from-browser edge -s -j "<url>"
```

## Gotchas

- MCP clients launched from a GUI may not see `uvx`: run `where uvx` and use the absolute path in
  that client's config.
- `maigret` without `--timeout`/`--top-sites` hammers sites and gets blocked; keep the timeout and
  drop to `--top-sites 500` when a full pass is not needed.
- `subfinder -all` is slow (minutes); run without `-all` for a fast pass.
- `instaloader` anonymous access is rate-limited by Instagram; a login is `instaloader --login <user>`
  (never store the session in the repo).
- `scrapling` is installed with the HTTP fetcher only. `scrapling install` (browser fetchers, hundreds
  of MB) is deliberately **not** run — `chrome-devtools` owns browsers on this host.
- OpenOSINT keeps its noisy, target-touching tools out of `tools/list`. `--allow-active` (or
  `OPENOSINT_ALLOW_ACTIVE=1`) is a scope decision, not a convenience flag.
- Everything here is CLI/MCP already wired by `config/agents/toolchain.json`; do not hand-edit any
  agent config.

## Reinstall / upgrade

```powershell
uv tool install maigret gallery-dl yt-dlp instaloader     # one package per call
uv tool upgrade --all                                      # keeps the four shims current
# subfinder + dnsx: download the windows_amd64 release zip, extract the .exe into
#   %USERPROFILE%\.local\bin
# openosint: bump the pinned version in config/agents/toolchain.json, then
#   claude mcp remove openosint -s user; codex mcp remove openosint; C:\lab\lab.ps1 agents
```
