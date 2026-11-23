## Critical

- [main.py:739](C:/lab/apps/content-factory/main.py:739), [tgapprove.py:156](C:/lab/apps/content-factory/tgapprove.py:156) — Each app process starts a Telegram `getUpdates` poller. `scripts/kuma-alert.cjs` also calls `getUpdates` for the same bot; concurrent polling can return Telegram 409 errors and interrupt approvals or chat detection. — Use one polling owner, or move Telegram approvals to a webhook; keep Kuma chat discovery out of the shared bot’s polling path.

## High

- [main.py:744](C:/lab/apps/content-factory/main.py:744), [autopilot.py:192](C:/lab/apps/content-factory/autopilot.py:192) — Run throttling is process-local, with no database lock or uniqueness guard. Multiple workers, app processes, or simultaneous manual runs can create duplicate posts and exceed per-day and queue caps. — Claim a run atomically in the database and enforce caps under the same lock; make post creation idempotent.
- [autopilot.py:237](C:/lab/apps/content-factory/autopilot.py:237) — Daily counts use UTC even though `run` accepts a timezone and blackout dates are plan-local concepts. Near local midnight, limits can reset early or late. — Store/use a configured per-brand timezone consistently for date counts, blackout checks, and scheduling.
- [autopilot.py:124](C:/lab/apps/content-factory/autopilot.py:124) — The dry-run guarantee depends on storing `ideation`; other approval paths must reject that state. Verify this across every approval endpoint before enabling dry-run autopilot. — Add an explicit shared approval-state check and an integration test proving an `ideation` post cannot be approved or published.
- [main.py:703](C:/lab/apps/content-factory/main.py:703) — Design autopilot calls `creator_design` without catching failure until the outer decorator handler; the content remains, but the run is recorded as “made” even if design generation fails. — Record partial outcomes and expose decoration failure in the run record/Home card.

## Medium

- [main.py:762](C:/lab/apps/content-factory/main.py:762) — The authenticated manual-run endpoint accepts no CSRF token. Cookie-authenticated cross-site form submissions may trigger costly generation and queue changes. — Require CSRF protection for state-changing cookie-authenticated routes.
- [autopilot.py:159](C:/lab/apps/content-factory/autopilot.py:159) — Brand tone, CTA, tag, and titles are interpolated into LLM instructions. Treat them as untrusted input; prompt instructions can be overridden, while the claims filter is not a complete safety check. — Delimit brand data as data, validate generated output, and preserve the human review gate.
- [autoclean.py:41](C:/lab/apps/content-factory/autoclean.py:41) — Cleanup archives all old autopilot rows in `review`, without checking for an approval or publication transition race. — Update only rows still eligible at execution time, and verify against the approval state machine.
- [photos.py:137](C:/lab/apps/content-factory/photos.py:137) — Cloudflare image filenames are deterministic by brand and hourly seed; a repeated request can overwrite an existing asset’s file. — Use unique filenames or content-addressed writes.
- [brandplan.py:20](C:/lab/apps/content-factory/brandplan.py:20) — `monthly_budget_usd` and `tier` are editable plan fields but do not enforce spend; the lab has no budget gate. — Remove or label these as informational until enforcement exists; never use them to imply paid-lane authorization.
- [main.py:744](C:/lab/apps/content-factory/main.py:744) — No tests shown for multi-process duplicate runs, timezone boundaries, or the Telegram poller/Kuma interaction. — Add focused regression coverage for those cases before enabling multi-worker operation.

## Low

- [autoclean.py:44](C:/lab/apps/content-factory/autoclean.py:44) — `sweep` accepts an unused `query` argument. — Remove it or use it to report which rows were archived.
- [autopilot.py:146](C:/lab/apps/content-factory/autopilot.py:146) — `parse_post` clips overlong text instead of rejecting it, which can cut off a sentence or CTA. — Retry with a length correction or flag the draft for review without silent truncation.

## UI plan verdict

The plan is sound in its goals, but a separate Vite app and component registries add a second frontend build and dependency surface for a single-owner lab.

Recommended sequence:

1. Keep `creator_ui.py` as the UI and improve the existing pages in place; reuse the current API, cookie auth, and Caddy route.
2. Deliver Home, Review, and Brands/plan first; add Design, Pipeline, and Assets only where they improve current workflows.
3. Set keyboard and WCAG 2.2 AA requirements from the start; verify each changed flow with focused browser checks.
4. Reassess a React frontend only if the server-rendered pages block a concrete workflow. If needed, build static assets and serve them through existing Caddy/content-factory routing; avoid a new service and registry dependency.
5. Remove old pages only after equivalent flows and auth behavior are verified.