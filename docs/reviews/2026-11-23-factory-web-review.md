## Critical

None found.

## High

- [main.py:876](/C:/lab/apps/content-factory/main.py:876) — Cookie-authenticated POST routes have no Origin/CSRF check. `SameSite=Strict` helps with cross-site requests, but sibling `*.lab.internal` origins may still be same-site. A forged request to the content approval route could bypass the human approval gate and put a post into scheduling. **Fix:** require a same-origin `Origin` (with a carefully defined fallback) or a CSRF token on state-changing requests. **Expert:** Security.

## Medium

- [webapi.py:247](/C:/lab/apps/content-factory/webapi.py:247) — `/api/review` combines up to 200 rows from each source, then truncates the merged queue to 200 without pagination. A large backlog in one source can hide pending items from another source. **Fix:** paginate the combined queue, or expose source-specific pages and a visible “more waiting” state. **Expert:** Backend correctness, UX.
- [webapi.py:307](/C:/lab/apps/content-factory/webapi.py:307) — Failed activity reads become an empty list, so the home page can present a database failure as “no recent activity.” `_brands()` similarly turns a failed last-run query into missing run history. **Fix:** preserve per-source read failures in the response and show an incomplete-data state. **Expert:** Backend correctness, UX.
- [Review.tsx:48](/C:/lab/apps/factory-web/src/pages/Review.tsx:48) — Approval removes the item optimistically before the server confirms it. On failure it is restored, but the current interface can briefly say it was approved only after the request resolves; a network timeout can still leave the user unsure whether the server recorded the decision. **Fix:** show a pending state on the card and reconcile by refreshing the queue after ambiguous failures. **Expert:** Data integrity, UX.
- [webapi.py:44](/C:/lab/apps/content-factory/webapi.py:44) — Review data and assets are capped per SQL source and again after merging, but the response does not indicate that a source hit its limit. Owners may mistake a partial queue for the full queue. **Fix:** return `has_more`/total counts or add cursor pagination and display it. **Expert:** Product, backend.
- [AppShell.tsx:257](/C:/lab/apps/factory-web/src/components/layout/AppShell.tsx:257) — The shell’s review badge fetch silently ignores errors, leaving no indication that its count is stale or unavailable. **Fix:** keep the badge unknown on failure and provide a refresh or accessible status message. **Expert:** Frontend, accessibility.

## Low

- [test_webapi.py:64](/C:/lab/apps/content-factory/test_webapi.py:64) — The fake database dispatches on SQL substrings, so these tests do not validate SQL against the actual schema or PostgreSQL behavior. **Fix:** add a small integration test against the project’s supported PostgreSQL schema for these queries. **Expert:** Tests.
- [Dockerfile:5](/C:/lab/apps/content-factory/Dockerfile:5) — The Node base image is digest-pinned and the lockfile is present, but this review did not independently verify the digest’s provenance or run a clean container build. **Fix:** record the image digest’s source in the image update process and verify the build in the project’s normal build gate. **Expert:** Supply chain, operations.

## UX/UI — top 7 improvements

1. Add pagination or a clear “showing the latest 200” control to Review.
2. Distinguish “no activity” from “activity could not load.”
3. Mark review actions as pending while the request is in flight, then refresh after uncertain network failures.
4. Show when the sidebar review count is unavailable instead of silently omitting it.
5. Offer a confirmation step for the `A` approve shortcut, or make the shortcut opt-in; approval can schedule a post.
6. Provide a clear route from the partial-queue warning to the missing source or retry action.
7. Test the interface at browser zoom and narrow widths, especially the horizontally scrollable brand filter tabs and mobile “More” navigation.

## Simplify — top 5

1. Replace SQL substring dispatch in `FakeDB` with explicit query fixtures or a small PostgreSQL integration fixture.
2. Give read results a shared shape that carries rows and failure state, rather than converting failures to `None` or `[]` at each call site.
3. Use one cursor-based pagination contract for the merged review queue.
4. Centralize the review-count fetch so the shell and Review page do not independently maintain it.
5. Keep the Docker build context and ignore rules documented together with a lightweight build verification step.

**Verification:** I read the requested commit diff and ran `git diff --check` (it reports a trailing blank line in `AppShell.tsx`). I did not run `npm ci`, build, or Vitest: this workspace is read-only, and those commands may write dependencies, build output, or caches. I did not run Docker.