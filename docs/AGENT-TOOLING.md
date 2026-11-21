# Agent tooling — one manifest, one renderer, one verify

Everything an agent on this host uses to build a product or make content lives in **one manifest**:

| Piece | Path |
|---|---|
| Manifest | `config/agents/toolchain.json` |
| Renderer | `scripts/sync-agents.ps1` |
| Shared helpers (manifest load, DSH origin, skill source) | `scripts/lib-agent-env.ps1` |
| Verify | `pwsh -File C:\lab\scripts\sync-agents.ps1 -Verify` and `pwsh -File C:\lab\scripts\e2e.ps1 -Verify` |

Nothing else may hold a second copy of a server, a skill or a tool path. Adding a tool means editing
the manifest and running the renderer — never hand-editing an agent's config.

## What the manifest owns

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

## One tool per job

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
| Code security | `semgrep` (+ `scripts/scan-images.ps1` for images) | CLI | trusting a green test run |
| Video | `hyperframes` / `openmotion` | skill + plugin MCP | — |
| Media assets | content-factory API (ComfyUI, TTS, whisper, sfx, beat, music, motion, lipsync) | HTTP | new local services |
| Render | `ffmpeg` | CLI | — |
| Documents | `office*` skills | DSH-bundled | — |
| Publish | Postiz | service | — |
| Metrics | Umami | service | — |
| Operate | `stack.ps1` / `selftest.ps1` / `e2e.ps1` | CLI | ad-hoc docker commands |

## Two deliberate exceptions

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

## External skill packs (installed once, junctioned everywhere)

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

## Reviewed and not adopted (and why)

| Thing | Verdict |
|---|---|
| [Graphiti MCP](https://github.com/getzep/graphiti) (`graphiy`) — temporal knowledge-graph memory | **defer.** Its own README calls the server a reference implementation: no auth, no authorization, no prompt-injection protection, and exposing it is a data-loss risk. It also needs a FalkorDB/Neo4j container, a port and an embedder — a new service, not an agent tool. Adopt only together with an authenticated front and a compose entry per `AGENTS.md`. |
| 21st MCP (ex-Magic, 12k React components) | **wired, off.** Entry `twentyfirst` exists but `enabled:false`: search is free but code retrieval is 2/day and the endpoint needs an `x-api-key`. Add the key to that server in the DSH MCP console, flip `enabled` to true, sync. |
| Playwright MCP | **reject.** `chrome-devtools` already owns the browser; a second driver is the flakiness this lab bans. Playwright stays a CLI/runner. |
| GitHub MCP, Sentry MCP, Supabase/Vercel/Stripe MCP, claude-mem, Context7, Vercel Agent Skills | account- or key-gated; see the gap table. `gh` already covers repo/PR work. |

## Top Claude Code / Codex plugins, mapped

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

## Account-synced connectors (not ours)

Claude Code also shows servers that come from the claude.ai account: `claude.ai Docs`, `Context7`,
`Stripe`, `Supabase`, `Vercel`, `Linear`, `Higgsfield`, Google Workspace, Zapier, Make, Airtable,
Semrush, Webflow, Spotify, IBKR and friends. They are not in the manifest and cannot be — they live in
the account, not in a file this repo renders. They are listed under `unmanaged` so nobody mistakes
them for drift, and none collides with a managed name. Manage them in the account's connector settings.

Two secret-hygiene notes that cost real time: `claude mcp get <http server>` **echoes the header value**
in plaintext (never run it on a shared screen), and old `*.bak-*` copies of `~/.cursor/mcp.json` may
predate the placeholder and hold a literal key — the renderer now prunes and ACL-protects that file
too, but rotate the key if an old copy ever leaked.

## Gaps this host cannot close alone

Covered locally instead: image (ComfyUI), speech (Kokoro), music (ACE-Step), ASR (whisper),
analytics (Umami), CRM (Twenty), publishing (Postiz), monitoring (Kuma), LLM traces (Phoenix),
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

## Add or change a tool

```powershell
# 1. edit config/agents/toolchain.json   (server / skill root / cli row)
# 2. render it everywhere
pwsh -File C:\lab\scripts\sync-agents.ps1 -Mcp -Skills
# 3. prove it, including the live DSH reload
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

## Expected WARNs (not drift)

- `mcp:unmanaged:codex:*` — Codex app plugins / a stale turbostarter entry, reported by design.
- `tool:act`, `tool:uv`, `tool:strix`, `tool:semgrep`, `tool:promptfoo` — optional tools; they WARN
  only if uninstalled.

## Related

- `docs/AGENTS-AUTOMATION.md` — the web/desktop/Android suites and the `e2e.ps1` runner.
- `skills/lab-automation/SKILL.md` — which tool to use for which surface.
- `AGENTS.md` — hard rules (one tool per job, no second copies, secrets stay out of the repo).

