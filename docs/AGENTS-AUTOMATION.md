# Agent automation — web, desktop, Android

Host-side automation for the AI agents on this machine. **No containers, no published ports, no
compose changes.** Tools live in `%LOCALAPPDATA%\Programs\lab-tools`; reports in
`D:\lab-data\reports\e2e`; the repo holds only code, config and the lockfile.

## Installed (verified 2026-11-17)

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

## One manifest, five agents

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

## One runner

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

## Shared skills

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

## CI

`.github/workflows/e2e.yml` is a static gate: `npm ci`, Playwright discovery, `node --check` on the
runner inputs (including `scripts/lab-dns.js`, which stays CommonJS), multi-document YAML parse of the
Maestro flows, toolchain-manifest validation (`config/agents/toolchain.json`: required servers, valid
transports, skill targets, CLI rows, no literal credential), a `git ls-files` credential scan, and the
"only Caddy publishes ports" check. The live suites cannot run on a hosted runner — they need
`*.lab.internal` and an emulator — so they stay host-local. `origin` is now
`https://github.com/xb3sox/lab.git`; the gate is validated locally (manifest check, multi-doc YAML
parse, `node --check`) and on push.

## Unresolved / user-owned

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







