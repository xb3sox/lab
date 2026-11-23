Reviewed `feat/lab-ui` at `444f010` against `main`. The worktree has unrelated untracked files; I excluded them. I verified the four autopilot fixes in `3087cf0` are present and found no regression in those fixes.

## Critical

None found.

## High

None found.

## Medium

- [compose.yaml:57](C:/lab/compose/apps/content-factory/compose.yaml:57) — **Cloudflare’s free image lane won’t receive its configured credentials.** Compose passes `CF_ACCOUNT_ID` and `CF_API_TOKEN`, while the app and both env examples use `CLOUDFLARE_ACCOUNT_ID` and `CLOUDFLARE_AI_TOKEN`. Pass the names the app reads, and keep the `.env.example` names aligned. **Ops/infra; backend reliability.**
- [main.py:2027](C:/lab/apps/content-factory/main.py:2027) — **A failed draft attachment leaves behind an unattached asset and file.** The handler commits the asset before `_attach_asset`; if attachment fails, it returns an error but leaves the asset pending. Validate the draft before rendering, and make asset creation/attachment atomic or clean up on failure. **Backend reliability/data integrity.**
- [CONTENT.md:369](C:/lab/docs/CONTENT.md:369) — **The auto-scheduler instructions say publishing remains in dry-run until Buffer is connected, but the repo handoff says publishing went live on 2026-11-23.** Update this as dated historical guidance or describe the current live setting and emergency stop. **Docs accuracy; ops.**

## Low

- [index.html:50](C:/lab/config/caddy/index.html:50) — **“Starts on demand” implies clicking ComfyUI starts it.** Caddy only proxies to the service; the documented startup action is `stack.ps1 up heavy`. Label the card as parked and show the start instruction. **Product/UX.**

## Simplify

1. Split [creator_ui.py](/C:/lab/apps/content-factory/creator_ui.py:885) into shared layout/helpers and focused page modules; it currently combines many pages in a 2,945-line file.
2. Remove the unused `main-card-wrap` class and `display:contents` wrapper from [index.html](/C:/lab/config/caddy/index.html:49).
3. Keep provider configuration names canonical in one place so Compose and examples cannot drift from the app.
4. Consolidate repeated page-level markup and styling through the existing shared UI helpers.
5. Review whether report, provider status, stock, and sound pages belong in the primary navigation or can be grouped under “More.”

## UX/UI

1. Add filters for status, channel, and brand to the review and pipeline queues.
2. Show each item’s publish state and next required action together, including when approval is stale or a job failed.
3. Keep full creative previews at their native aspect ratio, with a clear way to inspect them at larger size.
4. Make the ComfyUI card state actionable: explain how to start it, and distinguish parked from running.
5. Add concise success/error feedback beside the action that produced it, with keyboard focus returned to the relevant item after form submission.

Static review only; I did not run tests or Docker.