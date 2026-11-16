# CreatorOS technical design — review

Reviewed 2026-11-16. Source: the pasted "Technical Design" (all architecture provisional).
Verdict: **unusually rigorous spec, and the wrong thing to build first for a solo lab.** Adopt it as
the SaaS target architecture; build the vertical slice in `C:\lab` first.

## Keep (genuinely strong)

- **Approval snapshot hash + dispatch linearization point.** Approve exact snapshot, recheck after
  pause/expiry, immutable permit — this is the correct answer to autopilot risk and better than most
  shipped tools.
- **Processing vs Confirmed vs Unknown** for uploads, with readback and no blind re-upload. Rare and right.
- **Outbox + durable attempt before side effect**, idempotency key 409 on payload mismatch.
- **Usage reserve/settle ledger** and integer minor units with parent-locked refunds.
- **Explicit non-claims**: no SLA, no 24/7, no provider-log deletion without evidence, no legal
  opinion. That honesty is the document's best feature.
- **Defer list** (Kafka, K8s, OpenSearch, ClickHouse, Redis, vector service) — correct restraint.

## Change

1. **ADR-004 kills the product.** "Owned-media templates, no generative video" contradicts the
   dashboard's "Generate Video" and your whole lab direction. Split it: creation stays generative
   (the lab pipeline); CreatorOS is the publish/approve/learn layer. Or the mock is wrong — pick one.
2. **Cost floor contradicts the budget.** Temporal Cloud + Cognito + ECS/ALB/CloudFront + RDS +
   CloudWatch + Secrets Manager ≈ **$200–400/mo before a single user**. Your current target is
   $25/mo. Either the lab is a prototype and the SaaS is funded later, or this architecture is over-scoped.
3. **Multi-tenant RLS in alpha.** Keep `workspace_id` columns from day one; switch on `FORCE ROW
   LEVEL SECURITY` at tenant #2, behind negative tests. Doing it in the first slice adds SQL
   complexity with zero security benefit at one user.
4. **Temporal Cloud in alpha.** You already run Temporal locally (Postiz stack). Use the outbox +
   a poll worker for the first slice; adopt managed Temporal when approval signals and retries are
   proven, not before.
5. **YouTube-only alpha vs a 5-network mock.** The doc is disciplined; the mock is not. Align the
   UI to the real capability matrix: alpha = YouTube upload + drafts + CSV ledger + manual replies.
   Grey out everything else with "not connected", never fake charts.
6. **Eval gate is release-gated, not build-gated.** 100 authored cases before any model call will
   stall the slice. Use 20 smoke cases during build, 100 before external release.
7. **Missing: unit economics and the Autopilot permission matrix.** Add cost/post (AI tokens, render
   minutes, storage) and per-capability autonomy (draft/reply/publish/optimize) enforced server-side —
   the mock's single slider is unsafe.
8. **Missing: design tokens/UX spec.** The document has no information architecture for the dashboard
   you mocked; add it, or the first UI will drift.

## Reconciliation

| Area | Lab slice (now) | CreatorOS (later) |
|---|---|---|
| Tenancy | single workspace, tenant columns present | RLS + memberships + Cognito |
| Workflow | n8n + outbox + poll | Temporal Cloud |
| Data | existing Postgres | RDS + pgvector |
| Media | local ffmpeg/Remotion workers | sandboxed media worker |
| Publish | Buffer MCP → Postiz, YouTube | provider adapters |
| AI | Ollama local + adapter interface | OpenAI adapter, pinned snapshot |
| Money | manual/CSV | same ledger schema |

Share one domain model — the entity list in the design (workspace, brain_version, content_version,
approval, publication, commercial_event, learning_note, audit_event, usage_entry) is good enough to
use in the lab unchanged.

## Sequencing

1. **Slice 1 (lab, 2 weeks):** dashboard v0 + pipeline + approval + provenance + one real YouTube or
   Buffer post. Prove the loop.
2. **Gate 1:** 10 approved posts, zero take-downs, ≤$25 spend, provenance complete.
3. **Slice 2 (lab):** commercial CSV ledger + learning notes + weekly report on real outcomes.
4. **Gate 2:** observed demand (someone pays or a client asks) — only then port to AWS/CreatorOS.
5. **Slice 3 (SaaS):** RLS, Cognito, Temporal, deletion machinery, eval gate — in that order.

## Decisions

1. Is CreatorOS a single-user product (lab) or a paid multi-tenant SaaS? Everything downstream depends on this.
2. Does AI video creation belong in CreatorOS, or beside it? (ADR-004 says no; the mock says yes.)
3. What is the willingness to fund ~$300/mo cloud before revenue — or is the lab the product?
