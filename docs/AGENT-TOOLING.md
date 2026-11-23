# AGENT-TOOLING — one manifest for MCP, skills and CLIs

The single agent-tool manifest, how it is rendered into every agent, how skills propagate, what is deliberately owned elsewhere, and how the web/desktop/Android automation suites run.

**Contents** — Manifest · Automation suites 

## Manifest — one source, one renderer, one verify

Everything an agent on this host uses to build a product or make content lives in **one manifest**:

| Piece | Path |
|---|---|
| Manifest | `config/agents/toolchain.json` |
| Renderer | `scripts/sync-agents.ps1` |
| Shared helpers (manifest load, DSH origin, skill source) | `scripts/lib-agent-env.ps1` |
| Verify | `pwsh -File C:\lab\scripts\sync-agents.ps1 -Verify` and `pwsh -File C:\lab\scripts\e2e.ps1 -Verify` |

Nothing else may hold a second copy of a server, a skill or a tool path. Adding a tool means editing
the manifest and running the renderer — never hand-editing an agent's config.

### What the manifest owns

- `servers` — MCP servers rendered into Claude Code (user scope), Cursor, Codex, VS Code and DSH.
  `enabled:false` means "written disabled to DSH, removed from the CLI agents". An authenticated
  server declares `headerSource` (where the real value is read from, DSH) **and** `headerEnv` (the
  `${env:VAR}` placeholder written into the repo/Cursor files) — one without the other is a failure,
  never a guess.

  **Key rotation = one place.** If the `headerEnv` variable is set in the User environment, the
  renderer makes it authoritative: it overrides the value read from DSH, writes the new value to DSH
  and Claude, and Cursor/VS Code keep their `${env:VAR}` placeholder. So the only manual edit is the
  User environment variable, then `sync-agents.ps1 -Mcp`. With the variable unset, the DSH value is
  used exactly as before — no behaviour change for an existing setup. `-Verify` reports a WARN when
  the two disagree (rotation not yet propagated). Run the sync from a **fresh** shell: a session
  started before the change still holds the old Process value, which takes precedence over the User
  one.
- `skills` — `labOwnedRoot` (`C:\lab\skills`, repo-owned) + `thirdPartyRoot` (`~/.agents/skills`,
  neutral root) junctioned into every root a client actually reads. Junctions only; a junction always
  points at the real directory, never at another junction. Official discovery, checked 2026-11-21:

  | Client | Reads | Source |
  |---|---|---|
  | DSH | `~/.agents/skills` | live catalog |
  | Claude Code | `~/.claude/skills` — *"a `<skill-name>` entry … can be a symlink to a directory elsewhere on disk"* | [docs](https://code.claude.com/docs/en/skills) |
  | Cursor | `~/.agents/skills` **and** `~/.cursor/skills` (plus `~/.claude/skills`, `~/.codex/skills` for compat); only `~/.cursor/skills` syncs to Cloud Agents | [docs](https://cursor.com/help/customization/skills) |
  | Codex | `$HOME/.agents/skills` (user scope) — **not** `~/.codex/skills`; symlinked folders followed; catalog capped at 2% of context (`skills.max_context_tokens`, set to 10000 here) | [docs](https://learn.chatgpt.com/docs/build-skills) |
  | VS Code / Copilot | `~/.agents/skills` (Copilot personal skills; also `~/.copilot/skills`) | [docs](https://code.visualstudio.com/docs/agent-customization/agent-skills) |

  So there are **three** link targets, not four: Codex already reads the canonical root.
  The canonical root itself holds both real directories (pre-existing third-party skills) and
  junctions (lab-owned + vendored packs); the two mirrors hold **only** junctions, each pointing at
  a real directory — never at another link.
- `cli` — required/optional binaries and their version probe. The verifier uses this list; a missing
  required tool is a FAIL, an optional one a WARN.
- `unmanaged` — agent-local servers that exist outside this registry (Codex app plugins, a stale
  turbostarter entry). Reported, never deleted.
- `pluginOwned` — capability that another owner ships (see below). `sync-agents.ps1 -Verify` states
  whether each plugin-owned MCP server is in the DSH store; those servers are deliberately absent
  because the plugin connects them itself.
- `capabilities` / `roles` — planning data for this doc and for choosing a tool. No script enforces
  them; they are not a second registry.

### One tool per job

| Phase | Primary | Kind | Not this |
|---|---|---|---|
| Web inspect/debug | `chrome-devtools` | MCP | a second browser driver |
| Web scripted | `e2e.ps1 -Web` (Playwright) | runner | `npx playwright test` alone |
| Web one-off | `agent-browser` | CLI | — |
| Desktop | `agent-desktop` | CLI | — |
| Android | `maestro` | MCP/CLI | Appium for agent flows |
| Android system-level | `appium` + `uiautomator2` | runner | — |
| Code intelligence | `codegraph` | MCP | grep loops for the same answer |
| UI design | `stitch` | MCP | — |
| UI components | `shadcn` | MCP + skill | hand-rolled primitives |
| AI/prompt/agent eval | `promptfoo` | CLI | eyeballing an agent once |
| Code security | `semgrep` + `gitleaks` (+ `scripts/scan-images.ps1` for images) | CLI | trusting a green test run |
| Web vuln templates | `nuclei` | CLI | ZAP as a second scanner |
| Scrape without a browser | `scrapling` | CLI | adding a browser for static HTML |
| Recon — domain/DNS/WHOIS/CT | `openosint` | MCP (passive) | SpiderFoot, social-analyzer |
| Recon — usernames | `maigret` | CLI | sherlock, blackbird |
| Recon — social media | `gallery-dl` / `yt-dlp` | CLI | a per-site scraper |
| Recon — subdomains | `subfinder` → `dnsx` | CLI | sublist3r |
| 3D / Blender | `blender` (`mcp-for-blender`) | MCP (`generate_3d` denied: paid) | a second Blender driver, hand-edited MCP entries |
| Video | `hyperframes` / `openmotion` | skill + plugin MCP | — |
| Media assets | content-factory API (ComfyUI, TTS, whisper, sfx, beat, music, motion, lipsync) | HTTP | new local services |
| Render | `ffmpeg` | CLI | — |
| Documents | `office*` skills | DSH-bundled | — |
| Publish | Buffer (via content-factory) | service | — |
| Metrics | Umami | service | — |
| Operate | `stack.ps1` / `selftest.ps1` / `e2e.ps1` | CLI | ad-hoc docker commands |

**Recon lane.** Keyless and passive by default: `openosint` (MCP) answers domain, DNS, RDAP, CT-log,
dork and paste questions and deliberately hides its noisy tools; `maigret` (usernames),
`gallery-dl` + `yt-dlp` (social media metadata), `subfinder` → `dnsx` (subdomains) and
`instaloader` (Instagram) are host CLIs in `%USERPROFILE%\.local\bin`. Artifacts go to
`D:\lab-data\recon\<target>\<timestamp>\`. Nothing touches a target until it is in scope —
commands, scope gate and gotchas live in the `lab-osint` skill.

**Security lane.** `strix` (agent + 9 skills) owns the assessment; `semgrep` reads code, `gitleaks`
reads git history for secrets, `scripts/scan-images.ps1` (trivy) reads images, `nuclei` runs its
14.5k-template library (`%USERPROFILE%\nuclei-templates`, 47 MB) against a host you own. One scanner
per input — do not add ZAP, Grype or a second secrets tool.

```powershell
gitleaks git .            # history only; 6 known hits are test fixtures + one comment in compose
semgrep --config auto apps
nuclei -u <own-host>      # never a host outside your scope
```

Runtime form for agents: `skills/lab-automation` (web/desktop/Android) and `skills/lab-osint`
(usernames, domains, social media). This table is the inventory and the rationale; the skills carry the
commands an agent actually runs.

### Two deliberate exceptions

1. **Plugin-owned.** `openmotion` MCP is shipped and connected by the DSH profile plugin, and the
   `office*` / `dsh-doc` skills ship inside DSH. The manifest lists them under `pluginOwned` so the
   verifier reports rather than duplicates them. Copying either into `~/.agents/skills` would fork it.
2. **CLI-only.** `playwright`, `agent-browser`, `agent-desktop` and `appium` have no MCP entry on
   purpose: a second driver on the same page, window or device is how automation gets flaky.
3. **One bridge, for one client.** Codex cannot send a custom HTTP header, so `stitch` reaches it
   through `scripts/stitch-bridge.cmd` (stdio → `mcp-remote` → the remote server, with
   `X-Goog-Api-Key` injected from the User environment at spawn). It is declared as the server's
   `codex` override in the manifest, so Claude/Cursor/VS Code still use native HTTP and no secret
   enters `~/.codex/config.toml`. Nothing else gets a second transport.

### External skill packs (installed once, junctioned everywhere)

Third-party packs are cloned to `~/.agents/skill-sources/<pack>` and each `skills/<name>` is
junctioned into `~/.agents/skills`; the renderer then propagates it to the other roots clients read
(`~/.claude/skills`, `~/.cursor/skills`). Name collisions keep the existing skill and report the
skip — no pack may silently overwrite another. Each skill is invocable by name in every client:
`/skill-name` in Claude Code and Cursor, `/skills` or `$skill-name` in Codex.

| Pack | Skills | Licence | State |
|---|---|---|---|
| superpowers | TDD, debugging, verification, brainstorming, … | see source | pre-existing |
| [addyosmani/agent-skills](https://github.com/addyosmani/agent-skills) | 26 lifecycle skills: spec → plan → build → verify → review → ship, plus a11y, perf, security, observability | MIT | installed, **3 deliberately skipped** (`test-driven-development`, `debugging-and-error-recovery`, `using-agent-skills`) because a superpowers skill already owns that job |
| [usestrix/strix](https://github.com/usestrix/strix) | 9 security skills: pentest, API, OWASP Top 10, fix findings, CI scanning | Apache-2.0 | skills installed; CLI installed; **no scan run** (needs Docker + an LLM) |

Both packs are recorded in the manifest under `externalPacks` (provenance: source, licence, and the
collision decision). Pack-level files that skills reach with `../../` paths — `references/`,
`agents/` — are linked beside every root that holds the pack: two sources, five targets, declared as
`skills.support`. `e2e.ps1 -Verify` (`skills-support`) proves those five links resolve; it does not
scan every `../../` path a skill body may contain. `~/.cursor/agents` is left alone because Cursor
owns it, so the one persona reference reachable only from the Cursor root dangles there by design.

Strix first run (not done yet — it needs an LLM and a Docker sandbox image pull):

```powershell
$env:STRIX_LLM = 'openai/<model>'          # or any LiteLLM-routed provider
$env:LLM_API_BASE = 'http://<litellm>/v1'  # point it at the lab's LiteLLM to stay local
$env:LLM_API_KEY = '<litellm key>'
strix -n --target C:\path\to\app           # -n = non-interactive, exits non-zero on findings
```

Only ever point it at systems you own; it actively exploits what it finds.

### Reviewed and not adopted (and why)

| Thing | Verdict |
|---|---|
| [Graphiti MCP](https://github.com/getzep/graphiti) (`graphiy`) — temporal knowledge-graph memory | **defer.** Its own README calls the server a reference implementation: no auth, no authorization, no prompt-injection protection, and exposing it is a data-loss risk. It also needs a FalkorDB/Neo4j container, a port and an embedder — a new service, not an agent tool. Adopt only together with an authenticated front and a compose entry per `AGENTS.md`. |
| 21st MCP (ex-Magic, 12k React components) | **wired, off.** Entry `twentyfirst` exists but `enabled:false`: search is free but code retrieval is 2/day and the endpoint needs an `x-api-key`. Add the key to that server in the DSH MCP console, flip `enabled` to true, sync. |
| Playwright MCP | **reject.** `chrome-devtools` already owns the browser; a second driver is the flakiness this lab bans. Playwright stays a CLI/runner. |
| [ARTEX](https://github.com/BaaRai/ARTEX) (agentic pentest, 15k★, AGPL) | **reject.** Same slot as Strix, which is already installed: it needs PostgreSQL, its own MITM proxy and scanner toolchain, and the upstream repo was pulled for abuse. The dual-graph idea is the only thing worth copying, not the install. |
| SpiderFoot, [social-analyzer](https://github.com/qeeqbox/social-analyzer) | **reject.** Platforms, not tools: their own UI/API means a second source with its own port, slow scans, and (social-analyzer) AGPL. |
| sherlock, user-scanner, holehe, blackbird, snscrape, twint | **reject.** `maigret` is a superset of sherlock; user-scanner duplicates maigret + OpenOSINT; blackbird ships no license; holehe is stale since 2024; snscrape and twint are dead. |
| GitHub MCP, Sentry MCP, Supabase/Vercel/Stripe MCP, claude-mem, Context7, Vercel Agent Skills | account- or key-gated; see the gap table. `gh` already covers repo/PR work. |
| [DeerFlow](https://github.com/bytedance/deer-flow) | **reject.** A second research stack — its own UI, Python service and search config on top of SearXNG, which already is the search layer. Research here is a skill, not a service. |
| Activepieces | **reject — already recorded.** `docs/CONTENT.md` lists it as deliberately absent: n8n is the one workflow engine. |
| LangGraph | **reject.** An orchestrator service beside n8n and the agent clients is the second engine this lab bans; orchestration is `AGENTS.md` rules plus `apps/verify/workflow-*.json`. |
| HexStrike | **reject.** Same slot as `strix`, which is installed and already carries the 9 security skills. |
| Langfuse | **defer — already recorded.** +6 GB with ClickHouse on a SATA disk, and Phoenix already collects the LLM traces: `docs/ARCHITECTURE.md` → Resource budget. |
| OpenSandbox | **reject.** Docker already caps the stack at 20 GB; isolating generated code is `scripts/sandbox-run.ps1` (one mount, `--network none`, caps dropped, read-only root), not a platform. |
| Namevet, DomainHunter | **reject.** Small single-purpose scripts that `subfinder` + `dnsx` + `openosint` already cover. |
| Chatwoot, Plane, Listmonk, Penpot, Blender, Crawl4AI, TrendRadar | **not now.** Each is a new platform with its own DB, port, backup entry and monitor for zero current demand. When a project needs one: `compose/apps/_template`, one at a time. |
| "Human control center" — a projects / objectives / approvals / budgets UI | **reject.** Projects are `compose/apps/*`, objectives are `README.md` open work, approvals are the hard rules. A UI over those is a second orchestrator. |

A 40-tool "AI agent lab blueprint" (2026-11-22) was checked row by row against this table: its layer
model matches the lab — one registry, one gateway, knowledge, isolation, observability — but ~30 of
its tools already run here and every entry above would duplicate an owner. The four things it did
catch are in `README.md` → Open work: offsite backup, an external host-death canary, LiteLLM budget
caps, a disposable sandbox wrapper.

### Top Claude Code / Codex plugins, mapped

| Popular plugin/pack | Status here |
|---|---|
| Superpowers | ✅ skills installed |
| agent-skills (Addy Osmani) | ✅ installed (26) |
| Chrome DevTools MCP | ✅ `chrome-devtools` |
| Playwright CLI | ✅ `@playwright/cli` + `e2e.ps1 -Web` |
| Trail of Bits skills | ✅ `secure-workflow-guide` (+ `semgrep`, `scan-images.ps1`) |
| Strix (security agent) | ✅ CLI + 9 skills |
| Context7 (docs) | ⛔ needs `CONTEXT7_API_KEY` |
| Deep Trilogy / Plannotator / Shipyard / Local-Review | ⛔ overlapping workflow plugins; the lifecycle skills above cover the same ground without a second framework |
| Vercel Agent Skills | ⛔ account/deploy-gated, no deploy target yet |

### Account-synced connectors (not ours)

Claude Code also shows servers that come from the claude.ai account: `claude.ai Docs`, `Context7`,
`Stripe`, `Supabase`, `Vercel`, `Linear`, `Higgsfield`, Google Workspace, Zapier, Make, Airtable,
Semrush, Webflow, Spotify, IBKR and friends. They are not in the manifest and cannot be — they live in
the account, not in a file this repo renders. They are listed under `unmanaged` so nobody mistakes
them for drift, and none collides with a managed name. Manage them in the account's connector settings.

Two secret-hygiene notes that cost real time: `claude mcp get <http server>` **echoes the header value**
in plaintext (never run it on a shared screen), and old `*.bak-*` copies of `~/.cursor/mcp.json` may
predate the placeholder and hold a literal key — the renderer now prunes and ACL-protects that file
too, but rotate the key if an old copy ever leaked.

### Gaps this host cannot close alone

Covered locally instead: image (ComfyUI), speech (Kokoro), music (ACE-Step), ASR (whisper),
analytics (Umami), CRM (Twenty), publishing (Buffer), monitoring (Kuma), LLM traces (Phoenix),
browser/desktop/Android test drivers, doc/sheet/slide skills.

| Gap | Why it is open | Unblocked by |
|---|---|---|
| Hosting / deploy target | the lab serves `*.lab.internal` only; no public edge | a hosting decision + account (Vercel MCP, Fly, a VPS) |
| Payments | nothing wires checkout or billing | a Stripe-class account → its MCP server |
| Auth / user accounts | no IdP or session layer for shipped products | a decision (Supabase/Auth0/Clerk) + account |
| Transactional email | only local Mailpit (the turbostarter dev project) | a sending domain + key |
| Cloud error tracking | Phoenix traces LLM calls, not app exceptions | a Sentry account → `https://mcp.sentry.dev/mcp` |
| Figma handoff | free Figma MCP is ~6 calls/month, paid seat otherwise | paid Figma seat |
| Library-docs lookup | Context7 MCP needs `CONTEXT7_API_KEY` | free key |
| Voice cloning | ElevenLabs MCP needs a key; Kokoro already covers narration | key, only if cloning is required |
| Cloud video models | kie / WaveSpeed / Hedra are wired but never exercised | those API keys |
| iOS build / store | Xcode and the iOS simulator are macOS-only | a Mac or a cloud macOS runner |
| Offsite backup | one disk = total loss, RPO 24 h | a USB drive + restic |

**Rule:** every gap above is either an account the human owns or a product decision. Do not
paper over one by adding a second local driver or a fake local substitute.

### Add or change a tool

```powershell
## 1. edit config/agents/toolchain.json   (server / skill root / cli row)
## 2. render it everywhere
pwsh -File C:\lab\scripts\sync-agents.ps1 -Mcp -Skills
## 3. prove it, including the live DSH reload
pwsh -File C:\lab\scripts\sync-agents.ps1 -Verify
pwsh -File C:\lab\scripts\e2e.ps1 -Verify
```

`sync-agents.ps1` rules: preflight before any write (a missing CLI or command fails the run first);
backup every file it mutates, restore only if that file write fails; a server whose `headerSource`
resolves to nothing is skipped with a failure recorded (never written unauthenticated, never aborting
the whole render); `enabled:false` servers are removed from the CLI agents; credential-bearing backups
are pruned to the newest 3; secrets redacted from every message; stable key order; `unchanged:` skips.
The DSH origin is discovered (`$env:DSH_WEB_URL` → the app's listening port → none), never hardcoded;
with no API it WARNs and tells you to use **Sync config & refresh status**. Both `-Verify` modes write
no file: no run directory, no `summary.json`, no retention pruning (version probes may still touch a
tool's own cache).

A tool that installs a skill pack by itself — `genmedia init`, `npx skills add`, a vendor CLI — writes
only into `~/.agents/skills`. Run `sync-agents.ps1 -Skills` afterwards, or the other roots drift and
both verifiers fail loudly (that is how the missing `genmedia` / `kie-*` links were caught here).

### Expected WARNs (not drift)

- `mcp:unmanaged:codex:*` — Codex app plugins / a stale turbostarter entry, reported by design.
- `tool:act`, `tool:uv`, `tool:strix`, `tool:semgrep`, `tool:promptfoo` — optional tools; they WARN
  only if uninstalled.

## Automation suites — web, desktop, Android

Host-side automation for the AI agents on this machine. **No containers, no published ports, no
compose changes.** Tools live in `%LOCALAPPDATA%\Programs\lab-tools`; reports in
`D:\lab-data\reports\e2e`; the repo holds only code, config and the lockfile.

### Installed (verified 2026-11-17)

| Component | Version | Where |
|---|---|---|
| JDK (Temurin) | 21.0.13+9 | `%LOCALAPPDATA%\Programs\lab-tools\jdk21` |
| Maestro CLI | 2.12.1 | `…\lab-tools\maestro` |
| Appium + UiAutomator2 driver | 4.0.0 / 9.2.1 | `%APPDATA%\npm`, `%USERPROFILE%\.appium` |
| Allure | 2.46.1 | `%APPDATA%\npm` |
| chrome-devtools-mcp | 1.13.0 | `%APPDATA%\npm` |
| Playwright + allure-playwright | 1.65.1 / 3.14.0 | `C:\lab\node_modules` |
| Node, Git, Python, Chrome, VS Code, Android Studio, SDK+emulator+adb | as before | system |
| agent-browser / agent-desktop | 0.39.2 / 1.2.0 | `%APPDATA%\npm` |

Android: SDK `%LOCALAPPDATA%\Android\Sdk` with `cmdline-tools` (sdkmanager/avdmanager), adb,
emulator 37.2. Default AVD: **`Pixel_8_API35`** (Pixel 8, API 35 google_apis x86_64) — boots cold in
~100 s, Maestro + Appium both pass, emulator is shut down afterwards. `lab30` (API 30) was the earlier fallback; recreate it with
`sdkmanager "system-images;android-30;google_apis_playstore;x86"` + `avdmanager create avd -n lab30 -k "…" -d pixel_5` if API 35 ever breaks.

AVD facts learned the hard way:
- API 35 is the newest image where UiAutomator2 9.2.1 works; on API 36 it cannot start
  `io.appium.settings`, so Appium fails there (Maestro alone is fine).
- The pre-existing `android-34` image on this host cannot boot (`init: Failed to mount required
  partitions early … InitFatalReboot: signal 6`); its AVD (`demulator`) was left untouched.
- Android 11 writes `Wi‑Fi` with a non-breaking hyphen, so flows assert `Wi.Fi|Internet`
  (matches `Wi-Fi` on 11 and `Internet` on 12+).
- UiAutomator2 9.2.1 does not reliably install its `io.appium.settings` helper here (sessions then
  fail with "Activity class io.appium.settings/.Settings does not exist"). The runner pre-installs
  `settings_apk-debug.apk` from the driver bundle on an emulator it owns (`android:settings-apk`);
  it never installs anything on a reused device.
- `codegraph index` exists for `C:\lab` (73 files, 4.6k nodes), so code intelligence works now.

### One manifest, five agents

`config/agents/toolchain.json` is the single source (servers, skill roots, CLI probes, plugin-owned
exceptions). `scripts/sync-agents.ps1` renders it to:

| Agent | Target | Scope |
|---|---|---|
| Claude Code | `claude mcp add-json -s user` | user |
| Cursor | `~/.cursor/mcp.json` | global |
| Codex | `codex mcp add` → `~/.codex/config.toml` | global |
| VS Code | `C:\lab\.vscode\mcp.json` | workspace |
| DSH | `~/.dsh/dsh-mcp.json` + `/api/dsh-mcp-console/refresh` | global |

Managed servers, one per job: `chrome-devtools` (web), `maestro` (Android), `codegraph` (code),
`shadcn` (UI components), `stitch` (design, `https://stitch.googleapis.com/mcp`). `rea` is declared
`enabled:false`: written disabled to DSH and **removed** from the CLI agents so it cannot drift back.
Not in MCP on purpose — `playwright`, `agent-browser`, `agent-desktop`, `appium` — so no two drivers
fight for a page, a window or a device. Codex has no flag for arbitrary HTTP headers
(`--bearer-token-env-var` only), so `stitch` reaches Codex through a stdio bridge instead:
`scripts/stitch-bridge.cmd` runs `mcp-remote` and injects `X-Goog-Api-Key` from the User environment
at spawn time (declared as the server's `codex` override in the manifest). No secret enters
`~/.codex/config.toml`, and the other clients keep native HTTP. Codex entries without env are now
skipped when unchanged (`codex mcp get` compare); only the env-carrying `maestro` is re-applied each
run because Codex masks env values. `openmotion` (DSH plugin) and the `office*`/`dsh-doc` skills are
listed under `pluginOwned` and never copied.

Rules encoded in the sync script: preflight on `claude`/`codex` **and** on every managed command — a
missing binary throws before anything is written (in `-Verify` it is a FAIL row instead); a server whose
`headerSource` resolves to no headers is **skipped** with a failure recorded, so one unauthenticated
server never blocks the rest of the render or the skills; JSON files are backed up before a write and
restored only if that write fails (a failed CLI `add` is reported, not countered by restoring the
whole pre-run file, which would undo the servers that succeeded); backup copies of the credential-bearing
files are pruned to the newest 3; `unchanged:` skips identical files (byte compare) and unchanged Claude
entries are left alone (a remove+add per run dropped the server for live sessions); stable key order so
two runs are byte-identical; secrets redacted from every message; exit 1 with a failure list.
`.vscode/mcp.json` (repo) and Cursor's file both render the key as `${env:STITCH_API_KEY}`. Two files
still hold it literally — `~/.dsh/dsh-mcp.json` and `~/.claude.json` (written by `claude mcp add-json`) —
and both are inheritance-disabled per `AGENTS.md`. Codex is the one target re-registered on every run:
`codex mcp add` has no readable equivalent, so its config is re-added rather than compared. Maestro gets
`JAVA_HOME`/`ANDROID_HOME`/`--no-viewer`: stdio servers spawn without a login shell, and the viewer
would open a port.

The DSH origin is discovered at run time (`$env:DSH_WEB_URL` → the listening port of
`DeepSeek Harness.exe` → none). It used to be hardcoded `64371`, which silently stopped matching when
the GUI moved; a missing API now WARNs with the MCP-console instruction instead of a false PASS.

### One runner

```powershell
pwsh -File C:\lab\scripts\e2e.ps1 -Verify     # versions + MCP registration (Connected) + live DSH status
pwsh -File C:\lab\scripts\e2e.ps1 -All        # verify + web + desktop + Android + report
pwsh -File C:\lab\scripts\e2e.ps1 -Android    # boots AVD Pixel_8_API35, Maestro + Appium, then shuts it down
```

Each run writes `D:\lab-data\reports\e2e\<timestamp>\` with `summary.json` (`status: running` is
written first, then the final status), logs, `test-results\` (traces), Android/desktop screenshots and
`allure-report\index.html` (static, no server, no port). `-KeepDays` (default 14) prunes old runs.

Suites: `tests/web` (Playwright: 13 live vhosts at the **exact** codes `selftest.ps1` asserts, TLS
chain verified with `node:https` + `root.crt`, plus a landing-page flow; one retry like the gate),
`tests/desktop` (agent-desktop: launches a fresh Notepad, targets its own window id, closes only that
window — a pre-existing Notepad means SKIP, never touch), `tests/android` (dedicated-AVD flow with
`clearState`, read-only flow for a device the run did not start, then an Appium session that asserts
`current_activity` + Settings rows, PNG signature and dimensions).

Runner guarantees: `-Report` fails on zero results **and** on any `failed`/`broken` result (a green
report can no longer outlive a red suite); `-Android` reuses — never kills — a device the human
started, refuses to hijack an Appium already on 4723, kills only PIDs it spawned (`taskkill /T`),
never restarts the adb server, never wipes AVD data. `-All` includes Android because `Pixel_8_API35` boots reliably; a failing section becomes a FAIL row
instead of aborting the run.

### Shared skills

`skills/lab-automation/SKILL.md` is the lab-owned skill; `~/.agents/skills` is the canonical root for
third-party skills. `sync-agents.ps1 -Skills` junctions **every** skill from both roots into
`~/.agents/skills`, `~/.claude/skills`, `~/.cursor/skills` — 71 skills × 3 roots (grows with every external pack — run `sync-agents.ps1 -Skills` after installing one), verified by
`e2e.ps1 -Verify` (`skills` + `skills-support` rows). Codex is not a target: per OpenAI's docs its
user scope **is** `$HOME/.agents/skills`, so it already reads the canonical root (its
`~/.codex/skills/.system` stays Codex's own; `skills.max_context_tokens = 10000` in
`~/.codex/config.toml` keeps the catalog from being truncated, and `sync-agents.ps1 -Verify` fails if
that line disappears). Cursor also reads `~/.agents/skills` and `~/.claude/skills`, so a skill is
reachable through more than one of its roots; only `~/.cursor/skills` syncs to its Cloud Agents,
which is why that root is kept rather than pruned. Junctions only, and a junction always points at the
real directory: no copies, no link chains. Same-name conflicts are reported, never overwritten;
`-AdoptRealDirs` moves a duplicate real directory into the backup store first.

### CI

`.github/workflows/e2e.yml` is a static gate: `npm ci`, Playwright discovery, `node --check` on the
runner inputs (including `scripts/lab-dns.js`, which stays CommonJS), multi-document YAML parse of the
Maestro flows, toolchain-manifest validation (`config/agents/toolchain.json`: required servers, valid
transports, skill targets, CLI rows, no literal credential), a `git ls-files` credential scan, and the
"only Caddy publishes ports" check. The live suites cannot run on a hosted runner — they need
`*.lab.internal` and an emulator — so they stay host-local. `origin` is now
`https://github.com/xb3sox/lab.git`; the gate is validated locally (manifest check, multi-doc YAML
parse, `node --check`) and on push.

### Unresolved / user-owned

- `act` (0.2.98) and `uv` (0.13.9) are installed but optional in the manifest (`required:false`), so
  the verifier reports them as WARN only if they disappear. The runner appends the User PATH before
  probing: a shell started before an install would otherwise report the tool as missing forever.
- Claude Code's `shadcn` pending-approval entry was resolved by the re-registration; a project-scope
  duplicate at `C:\Users\basem\.mcp.json` was retired (backed up to
  `%LOCALAPPDATA%\Programs\lab-tools\agent-backups\home\`). If Claude reports a conflicting scope
  again, that is a stray `.mcp.json`, not the manifest.
- Codex app servers (`codex_app`, `cua_repl`, `node_repl`, `turbostarter`) are listed in the manifest
  as `unmanaged`: reported, never deleted.
- `codegraph` is registered in five agents and `C:\lab\.codegraph\` holds the index; re-index after
  large refactors with `codegraph index` (user's decision).
- `npm run e2e:web` / `e2e:report` use `D:\lab-data\reports\e2e\manual` — a hand-run pair, separate
  from the timestamped runner dirs; the report command does not clean old results itself.
- Nothing in this framework is included in the lab gate (`lint.ps1`/`selftest.ps1`); they must
  keep passing on their own.
- Do not add `"type": "module"` to `package.json`: `scripts/lab-dns.js` is CommonJS and the
  `lab-dns` scheduled task breaks at its next run (caught during QA).
- The desktop suite SKIPs while any Notepad window is open (it refuses to touch user data).

## Related

[README](../README.md) · [AGENTS](../AGENTS.md) · [Architecture](ARCHITECTURE.md) · [Operations](OPERATIONS.md) · [Content](CONTENT.md) · [Media](MEDIA.md)
