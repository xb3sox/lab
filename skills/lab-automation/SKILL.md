---
name: lab-automation
description: Drive or test the C:\lab stack across web, desktop and Android from one place. Use when a task needs browser automation against *.lab.internal, a real Windows GUI action, or Android emulator/phone automation (Maestro, Appium, adb). Covers tool choice, run commands, artifacts and known gotchas.
---

# Lab automation — which tool, how to run

Repo `C:\lab`, data `D:\lab-data`. Nothing here adds containers or ports; everything is host-side.

## Pick one tool per surface

| Surface | Use | Not |
|---|---|---|
| Web — inspect/debug a page as an agent | MCP `chrome-devtools` | don't add a second browser driver |
| Web — scripted regression | `pwsh -File C:\lab\scripts\e2e.ps1 -Web` | `npx playwright test` alone lacks the runner's env |
| Web — one-off CLI poke | `agent-browser` | not for CI suites |
| Desktop — any Windows GUI | `agent-desktop` (`tests/desktop/desktop.ps1`) | MCP `agent-desktop mcp` exists but CLI keeps it out of tool catalogs |
| Android — agent-driven flows | MCP `maestro` or `maestro --device <serial> test <flow>` | don't drive the same device with two frameworks at once |
| Android — scripted/system-level checks | `appium` + `uiautomator2` (`tests/android/appium-smoke.mjs`) | — |
| Code intelligence | MCP `codegraph` (needs `codegraph init C:\lab`) | — |

## Run

```powershell
pwsh -File C:\lab\scripts\e2e.ps1 -Verify     # versions + MCP registration (Connected) + live DSH status
pwsh -File C:\lab\scripts\e2e.ps1 -All        # verify + web + desktop + Android + report
pwsh -File C:\lab\scripts\e2e.ps1 -Android    # opt-in; needs a bootable device
pwsh -File C:\lab\scripts\sync-agents.ps1 -Mcp -Skills
```

Exit 1 on any FAIL. `summary.json` (in `D:\lab-data\reports\e2e\<timestamp>\`) starts as
`status: running`, then lands as `passed` / `passed-with-skips` / `failed`. `-KeepDays 14` prunes.

`npm run e2e:web` + `npm run e2e:report` is the hand-run pair; it writes
`D:\lab-data\reports\e2e\manual\` and does not clean old results.

## Gotchas (cost real time)

- TLS: vhost tests verify the lab CA with `node:https` + `root.crt`. Chromium cannot read
  `NODE_EXTRA_CA_CERTS`, so browser contexts use `ignoreHTTPSErrors` — that flag is not evidence.
- Results dirs are mandatory (`ALLURE_RESULTS_DIR`, `PLAYWRIGHT_OUTPUT_DIR`); the runner sets both so
  a run never writes into the repo or reuses another run's files.
- `-Report` fails on zero results **and** on any failed/broken test. Never treat its PASS as the test
  verdict.
- Desktop: exit 2 = SKIP. It SKIPs when any Notepad window is already open (it will not touch user
  data) and needs an interactive, unlocked session.
- Android works on AVD **`lab30`** (API 30): `-Android` boots it (~100 s), runs Maestro + Appium, then
  shuts it down. Do not use the `demulator`/API-34 AVD (unbootable image) or API 36 (UiAutomator2
  9.2.1 cannot init `io.appium.settings` there). Android 11 writes `Wi‑Fi` with a non-breaking
  hyphen, so flows assert `Wi.Fi|Internet`.
- With a phone/other emulator already attached the runner reuses it read-only: it never kills or
  wipes a device it did not start, and refuses to hijack an Appium already on 4723.
- Maestro + Allure need Java: `%LOCALAPPDATA%\Programs\lab-tools\jdk21`. MCP stdio entries carry
  `JAVA_HOME`/`ANDROID_HOME` (no PATH) — agents spawn servers without a login shell. A fresh terminal
  inherits the User PATH; this chat session may not.
- Appium: `%APPDATA%\npm\appium.cmd --port 4723`, driver `uiautomator2`; killing the wrapper without
  `/T` leaves 4723 held (the runner checks the port before and after).
- Only Caddy publishes ports. The report is a static file, never served.
- `.vscode/mcp.json` and Cursor's config reference `${env:STITCH_API_KEY}`; the variable is set in the
  User environment. Never put the key in a repo file.
- Never add `"type": "module"` to `package.json` — `scripts/lab-dns.js` is CommonJS and the
  scheduled DNS task dies.
- Existing gate (`scripts/lint.ps1`, `scripts/selftest.ps1`) must stay green; this framework touches
  no compose file.


