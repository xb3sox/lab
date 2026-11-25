# Docs index — load the section, not the file

Read `AGENTS.md` (rules) and the `README.md` state block first. Everything else is task-specific:
open the one row that matches the job and read that section, not the whole file.

| You are about to… | Read | Do not read |
|---|---|---|
| restore the host, touch networks/data layout, understand a trap | `ARCHITECTURE.md` → the matching Step / "Known traps" row | all of it |
| run a phase and prove it, bump an image, read the CVE ledger | `OPERATIONS.md` → Verification ledger / Setup matrix / Image CVE ledger | all of it |
| change the CreatorOS pipeline, an API body, publishing | `CONTENT.md` → the section for that endpoint/step | all of it |
| change autopilot, Telegram approval or the `/app/` web app | `CONTENT.md` → Autopilot · Telegram one-tap approval · Web app | all of it |
| touch motion/music/TTS/lipsync/upscale lanes | `MEDIA.md` → that lane only | all of it |
| add/remove an MCP server, skill, CLI probe, or run e2e | `AGENT-TOOLING.md` → capability matrix / that surface | all of it |
| secure, back up, restore, or audit permissions | `AGENTS.md` → Secrets · Backups · Verify | — |
| know what exists and what is next | `README.md` → State at handoff · Open work | — |

Sizes (2026-11-22): AGENTS 11 KB · README 19 KB · ARCHITECTURE 75 KB · OPERATIONS 68 KB ·
CONTENT 52 KB · MEDIA 112 KB · AGENT-TOOLING 31 KB. The two big ones are reference manuals, not
onboarding. Grep them (`rg '<term>' docs/`) and read the hit, plus one screen either side.
