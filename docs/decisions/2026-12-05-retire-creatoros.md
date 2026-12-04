# Retire CreatorOS → Postiz + n8n + AI apps

Status: **superseded** the same day by the minimal-lab cleanup: content-factory, Buffer and browserless were removed outright (phases 1–3 skipped; image cards went with browserless). Phase 0 (freeze, export, archive, tag `creatoros-final`) was done.

Original status: proposed (owner, 2026-12-05). Supersedes the 2026-12-05 "split CreatorOS into its own repo" plan
and the 2026-11-29 social-studio plan (autopilot is dropped, not just its guards).

## 🎯 Goal
Replace content-factory + factory-web (~51k lines) with tools already running or paid for.

| Job | New owner |
|---|---|
| Ideas | ChatGPT Tasks · Gemini scheduled actions · Postiz RSS → drafts |
| Drafts | n8n → LiteLLM (`writer` = z.ai GLM Flash, free) → Postiz **draft** |
| Media | ChatGPT images · Gemini Veo / Nano Banana · Meta Vibes (manual, upload to Postiz) |
| Approve | owner moves Postiz draft → scheduled (UI, or Telegram tap via n8n) |
| Publish | Postiz, all networks · reels: Postiz if Instagram passes, else the phone app |
| Analytics | Postiz analytics + Metricool |

## 🔒 Rules (set in AGENTS.md before phase 3)
- **Approval point:** a Postiz draft; only the owner schedules it. n8n never sends a `schedule` type.
- **Stop publishing:** `docker stop postiz` (or `lab.ps1 stop apps`). Replaces `PUBLISH_DRY_RUN=1`.
- Consumer AI apps stay manual (their terms bar scripting). No paid key without the LiteLLM budget gate.
- Postiz API key lives in n8n credentials, never in workflow JSON.

## 🪜 Phases (each gate = owner yes)

0. **🧊 Freeze + export**
   - Autopilot paused on every brand. Publications today: 0 queued, 1 failed (checked 2026-12-05); re-check, cancel any queued.
   - Export brand voice, facts and lessons → `config/brands/<brand>.md` (prompt input for n8n).
   - `pg_dump factory` + `D:\lab-data\media\content-factory` → `D:\lab-data\archive\creatoros-2026-12`.
   - Git tag `creatoros-final`; keep image `content-factory:0.1.0`.
1. **🧪 Postiz pilot** (writes to live Postiz)
   - Draft gate: an API-created draft stays unpublished until its status changes.
   - Instagram: Postiz `STORAGE_PROVIDER=cloudflare` + existing R2 bucket (owner keys; media becomes public by URL;
     existing `/uploads` stay local and in backup) · Meta app (owner) · connect · one test post.
   - ✅ Instagram passes → Buffer goes in phase 4 · ❌ → Instagram stays on Buffer, rest continues.
2. **✍️ n8n flows** (`apps/verify/workflow-*.json` + `n8n-sync.ps1` list; `errorWorkflow` kept)
   - Postiz via the **HTTP Request node** (n8n and postiz share `core_edge`); no community node install.
   - `workflow-draft`: schedule → SearXNG/RSS headlines → LiteLLM `writer` + brand md → Postiz draft →
     Telegram card with ✅/❌ (signed callback data, owner chat only).
   - `workflow-approve`: Schedule trigger polls Telegram `getUpdates` (no public webhook on a tailnet) →
     ✅ = Postiz `schedule`, ❌ = note on draft. One bot, one poller: set content-factory `TELEGRAM_APPROVE=0` first.
3. **🔀 Parallel run (1–2 weeks)**
   - Each brand × network belongs to exactly one system. content-factory stays up as fallback, autopilot off.
   - ✅ when the owner has approved ≥ 10 posts end-to-end without opening `/app/`.
4. **✂️ Cutover** (one PR)
   - Remove content-factory: compose `include`, Caddy `factory` block, `hosts-admin.ps1`, Kuma monitor,
     `backup.ps1` (paths + RAG checks at lines 39–42), `lint.ps1` allowlist, `selftest.ps1` / `system-selftest.ps1` /
     `go-live-check.ps1` steps, `worker-watchdog.ps1`, `verify-live.ps1`, `creator-selftest.py`,
     `test-postgres-api.ps1`, `rag-regression.py`, landing page card.
   - Delete `apps/content-factory`, `apps/factory-web`, `apps/reels`, n8n `rag-daily` + `verify-live`.
   - Rewrite AGENTS.md / README / RUNBOOK; close PRs #53, #55, #57 and the project board.
   - Keep the `factory` DB and Buffer keys 4 weeks, then drop.
5. **🧹 Follow-on cuts** (verify each has no other user first)
   - `browserless` (only RAG + design used it) · `tts` · `whisper` · `garage` · `open-webui`.

## ⚠️ Lost on purpose
Autopilot · rejection-based brand learning (→ brand md, edited by hand) · weekly Telegram report (→ Postiz analytics) ·
RAG knowledge base · branded image cards (`design.py`) · reel auto-captions (→ Vibes / Veo / CapCut) ·
per-asset provenance (AI apps embed C2PA / SynthID). Postiz design editor and clipper need extra self-host config: unverified.

## ↩️ Rollback
Before phase 4: switch the brand back in content-factory. After: `git revert` the cutover PR, restore the `factory` dump if dropped, `lab.ps1 up apps`.

## ✅ Verify
- Every phase: `lab.ps1 lint` · `compose config --quiet` = 0 · `lab.ps1 test`.
- Phase 2: a draft lands in Postiz; Telegram ✅ schedules it; ❌ keeps it a draft; a stranger's tap is refused.
- Phase 4: `lab.ps1 audit` no drift · `lab.ps1 drill` passes · `git grep -n "content-factory\|factory.lab"` empty.
