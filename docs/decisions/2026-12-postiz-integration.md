# Postiz integration

Status: shipped. Temporal exception approved by the owner 2026-12-05 (recorded in `AGENTS.md`). Setup: `docs/RUNBOOK.md` → Postiz.

1. Discover Postiz accounts via its private Compose address and workspace API key. Keep credentials server-side. Verify that disabled integrations are filtered and redirects cannot forward the key.
2. Extend the Brands channel picker with an explicit provider and a single destination per network. Link to Postiz for OAuth consent and refresh the accounts after the operator returns. Preserve existing Buffer selections.
3. Bind the provider and destination to the approved publication before dispatch. Send through the existing queue and claim path. Treat ambiguous Postiz submissions as unknown and reconcile by provider ID when available. Never fall back to Buffer or Telegram after a Postiz submission.
4. Prepare digest-pinned Postiz and its required private Temporal runtime, pending approval of an exception to the lab's single workflow engine rule. Reuse Postgres with separate databases and roles and the existing Redis where supported. Expose Postiz only through Caddy and keep OAuth callback secrets out of access logs.
5. Verify approval, dry-run, ambiguous responses, media, channel selection, and Buffer regressions. Check Compose and lint before any approved deployment. Validate OAuth on the tailnet with an owner-authorized account and submit the PR with setup steps.

Postiz 2.12 and later require [Temporal](https://docs.postiz.com/self-host/configuration/reference). Account discovery uses the [integrations API](https://docs.postiz.com/public-api/integrations/list). Existing Buffer routes use its [GraphQL API](https://developers.buffer.com/guides/introduction.html).
