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

## One MCP source, five agents

`config/agents/mcp-servers.json` is the single source. `scripts/sync-agents.ps1` renders it to:

| Agent | Target | Scope |
|---|---|---|
| Claude Code | `claude mcp add-json -s user` | user |
| Cursor | `~/.cursor/mcp.json` | global |
| Codex | `codex mcp add` → `~/.codex/config.toml` | global |
| VS Code | `C:\lab\.vscode\mcp.json` | workspace |
| DSH | `~/.dsh/dsh-mcp.json` + `/api/dsh-mcp-console/refresh` | global |

Managed servers, one per job: `chrome-devtools` (web), `maestro` (Android), `codegraph` (code),
`stitch` (design, URL corrected to `https://stitch.googleapis.com/mcp`). Not in MCP on purpose —
`playwright`, `agent-browser`, `agent-desktop`, `appium` — so no two drivers fight for a page,
a window or a device. Codex has no flag for arbitrary HTTP headers (`--bearer-token-env-var` only),
so the authenticated `stitch` server is deliberately skipped there instead of registering a 401.

Rules encoded in the sync script: preflight on `claude`/`codex` **and** on every managed command
(a missing binary fails the run before anything is written); backup before each file or CLI mutation,
including `~/.claude.json` and `~/.codex/config.toml`, with restore on a failed write; abort — never
write `{}` — when a server's secret source cannot be resolved; per-write exit codes; `unchanged:`
skips identical files; stable key order so two runs are byte-identical; secrets redacted from every
message; exit 1 with a failure list. `.vscode/mcp.json` (repo) and Cursor's file both render the key
as `${env:STITCH_API_KEY}`; the variable exists in the User environment, and the files that still hold
it literally (`~/.claude.json`, `~/.dsh/dsh-mcp.json`, their backups) are inheritance-disabled per
`AGENTS.md`. Maestro gets `JAVA_HOME`/`ANDROID_HOME`/`--no-viewer`: stdio servers spawn without a
login shell, and the viewer would open a port.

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

`skills/lab-automation/SKILL.md` is junctioned into `~/.agents/skills`, `~/.claude/skills`,
`~/.cursor/skills`, `~/.codex/skills` by `sync-agents.ps1 -Skills`. Existing unrelated skills are
left untouched; same-name conflicts are reported, not overwritten.

## CI

`.github/workflows/e2e.yml` is a static gate: `npm ci`, Playwright discovery, `node --check` on the
runner inputs (including `scripts/lab-dns.js`, which stays CommonJS), multi-document YAML parse of the
Maestro flows, MCP JSON validation, a `git ls-files` credential scan, and the "only Caddy publishes
ports" check. The live suites cannot run on a hosted runner — they need `*.lab.internal` and an
emulator — so they stay host-local. **The framework is not committed yet and the repo has no git
remote, so this workflow has never run; it is validated locally (multi-doc YAML parse, `node --check`,
actionlint).**

## Unresolved / user-owned

- `C:\lab` has no git remote → Actions cannot be pushed or executed here; commit the framework before
  treating the workflow as a gate.
- Claude Code lists `shadcn` as *pending approval*; approving it needs an interactive `claude` run.
- Codex still carries a stale unauthenticated `stitch` entry from before this framework; delete it
  with `codex mcp remove stitch` if you do not want a permanently failing HTTP server listed.
- `codegraph` is registered in five agents but `C:\lab` has no `.codegraph/` index, so code
  intelligence for this repo is empty until `codegraph init C:\lab` is run (user's decision).
- `npm run e2e:web` / `e2e:report` use `D:\lab-data\reports\e2e\manual` — a hand-run pair, separate
  from the timestamped runner dirs; the report command does not clean old results itself.
- Nothing in this framework is included in the lab gate (`lint.ps1`/`selftest.ps1`); they must
  keep passing on their own.
- Do not add `"type": "module"` to `package.json`: `scripts/lab-dns.js` is CommonJS and the
  `lab-dns` scheduled task breaks at its next run (caught during QA).
- The desktop suite SKIPs while any Notepad window is open (it refuses to touch user data).






