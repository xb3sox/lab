# Plan: AI Social Studio on the existing lab

Status: **draft v3. Nothing has been created yet.** v2 follows a Fable review against the code; v3 adds the CreatorOS look.
Product: `/app/` (factory-web) **becomes CreatorOS**, dark first with a light theme, following the two concept designs and
`OneDrive\Products\creatoros\docs\DESIGN.md`. No new app. Cards without real data stay hidden.
Autonomy: Manual · Assist · Approve · **Autopilot**. The owner chose full autopilot, behind guards (epic 🤖 Autopilot).
Decisions (2026-11-29): keep Buffer, 0 SAR, autopilot go-live first, start with LinkedIn, X and Instagram.
Agents are content-factory stages. Autopilot stays on content-factory's own in-process tick. n8n keeps
RAG, verify and error-handler. No second scheduler.

## 1. User journey

There is one place to start (`/app/` Home), one place to decide (Telegram or Review), and one place to learn (Home).

```
Home ─▶ 1 Connect   Brands: pick each network's Buffer account from a list   ✔ tick per network
     ─▶ 2 Practice  brand = "Test run": drafts reach Review / Telegram as 👍/👎 only, never posted
     ─▶ 3 Go live   brand = "On": approved posts auto-schedule 09:00 / 18:00
     ─▶ 4 Approve   Telegram Approve / Reject; a reject asks for one line, which becomes a lesson
     ─▶ 5 Learn     Sunday Telegram report + Home "last 7 days"
     ─▶ 6 Autopilot slider at "Autopilot": guarded posts go out alone, each with a Telegram "Cancel" window
Pause = the "Pause AI" button (all brands, instant). Stop everything = PUBLISH_DRY_RUN=1 (owner).
```

Screens (CreatorOS sidebar). Only these, each reusing an existing page:

| Screen | Was | Shows |
|---|---|---|
| Command Center | Home | next step, autopilot status, top opportunity, pipeline strip, upcoming approvals, what worked |
| Discover | (new, from K) | opportunities with a 0–100 score, trend source link |
| Create | Design + Assets | make or edit a post |
| Publish | Review + Pipeline | Ideation → Review → Scheduled → Posted |
| Intelligence | (new, from M) | what worked, lessons |
| Settings | Brands | channels, autonomy, voice, facts |

Hidden until there's a real source: Revenue, Followers/Reach, Engage, Audience.

Rules:
- Home's headline is always the **one next step**: no brand → no channel → test run → live → N waiting.
- Media posts (all Instagram posts, and all reels) arrive in Telegram for the owner to tap Share. Home calls
  these "Sent to you to share", not "Published".
- No new apps, no new logins. Every post needs a human yes **except** on a brand set to Autopilot, which passes the 🤖 Autopilot guards.

Already built, so no issues for these: the Off / Test run / On toggle per brand, Home review cards, Telegram
Approve/Reject, the weekly Telegram report (`report.py`), SearXNG headlines in autopilot, web rejects becoming lessons,
and backups of new tables (`pg_dumpall`).

## 2. GitHub setup (copies the NextJob project, which already works)

**Project** `AI Social Studio` (Projects v2, private, linked to `xb3sox/lab`)
- Short description: "Lab → CreatorOS: 6 epics (🚀 Go-live · 🎨 CreatorOS UI · 🔍 Research · 📊 Learn · 🤖 Autopilot · 🧰 Ops)".
- README, 3 lines: what each view is for; work P0 → P2; type `label:human` in a filter to see what needs you.
- **Fields**:
  - Status: Todo · In Progress · In Review · **Blocked** · Done
  - Priority: P0 · P1 · P2
  - Size: S · M · L
  - Epic: the 6 epics above
  - Model: Fable · Opus · Sonnet · Haiku · Human
  - Built in: Parent issue, Sub-issues progress, Linked pull requests
- **Views** (3, no more):
  - 🗂️ Backlog: table, `is:open`, grouped by Epic, sorted by Priority
  - 📋 Board: board by Status, `is:open -label:epic`
  - 🙋 Needs me: table, `is:open label:human`
- **Workflows** on: auto-add sub-issues, item added → Todo, PR linked → In Progress, PR merged → Done,
  item closed → Done, auto-close issue.

**Labels** (the NextJob set, plus one)
- `type:feature`, `type:bug`, `type:chore`
- `epic`
- `human` (needs the owner: approval, keys, a judgement call)
- `agent-ready` (fully specified)
- `needs-triage`
- `release-blocker` (must be Done before its epic closes)
- `safety` (can post, spend, or touch secrets: Opus writes it, Fable reviews it)

No milestones and no dates: the Epic field and P0 → P2 order the work, and blocked-by links carry the dependencies.

**Epics** = 6 parent issues, labelled `epic`, titled `epic: 🚀 Go-live — first real posts on LinkedIn, X, Instagram`.
Each epic body has three sections: 🎯 Goal · 🧩 Sub-issues (work P0 → P2, respect blocked-by) · 🤖 How agents work here
(AGENTS.md rules, `lab.ps1 lint` + `test -SkipLive`, no restart without an ask).

**Issue** = a native sub-issue of its epic. Title is a Conventional Commit: `feat(web): …`, `fix(publisher): …`, `chore(ops): …`.
Body:
```
## 🎯 Goal        one or two lines, user-visible
## ✅ Acceptance  2–4 checkboxes
## 📁 Files       where the work is
## 🔍 Verify      the command or screen that proves it
## 🤖 Notes       Epic · Model · Owner (agent-ready | human) · Depends on #n
```

**Repo files** (one PR on a branch):
- `.github/ISSUE_TEMPLATE/` with `feature.yml`, `bug.yml` (same 5 sections) and `config.yml` (blank issues off)
- `.github/pull_request_template.md`: Goal · Verify output · Risk/rollback · boxes (lint clean, `test -SkipLive` PASS,
  no restart without an ask, no secrets)

**Gate**: branch protection is blocked on this free private repo (403), so the gate is `.githooks/pre-push` plus the
PR template. One issue = one branch = one PR with `Closes #n`. A `safety` PR gets a second-model review before the owner merges.

Model fit:
- **Fable**: judgement work (UX, specs, spikes, safety review)
- **Opus**: risky code (anything that can post, retry or spend)
- **Sonnet**: normal features, UI and tests
- **Haiku**: docs and chores
- **Human**: owner-only steps

## 3. Issues

### 🚀 Go-live

| # | Title | Scope · labels | P | Size | Model | Blocked by | Done when |
|---|---|---|---|---|---|---|---|
| 3 | (exists) Full self-test never queues posts in live mode. Fix the body to say P0, add labels | publishing · safety | P0 | M | Opus | – | its 4 boxes |
| G | Owner: rotate the healthchecks ping URL | infra · human | P0 | S | Human | – | old URL dead, canary green |
| B | Brands: pick each network's Buffer account from a read-only channel list, ticked when connected, shown outside Advanced | publishing | P0 | M | Opus | – | no id pasted; never calls createPost; token never in URL or log; free-plan or queue limits shown as a clear error |
| C | Owner: pick Buffer accounts for each brand | human | P0 | S | Human | B | 3 ticks per brand |
| D | Test-run drafts reach Review / Telegram as 👍/👎 (lesson), never approvable; ideation no longer fills `max_queue` | autopilot | P0 | M | Opus | – | test-run draft visible in Telegram; no approve path; queue does not stall at 10 |
| T | Telegram reject asks for a one-line reason, which becomes a lesson | autopilot | P1 | S | Sonnet | – | reason saved as an "Avoid:" note |
| S | Handed-off posts show "Sent to you to share", not "Published" | web · publishing | P1 | S | Sonnet | – | Home + Pipeline wording; counts still correct |
| X | Failed / unknown post: one Home card with the reason + one action (retry once / dismiss) | publishing · safety | P1 | M | Opus | – | retry re-checks approval; `unknown` never auto-reposts |
| W | Owner: practice week. Brand on Test run, 👍/👎 ≥ 10 drafts | human | P0 | S | Human | C, D | ≥ 3 lessons recorded |
| E | Owner: first real posts end to end, approved by the owner | publishing · human | P0 | S | Human (Opus observes) | #3, W | LinkedIn + X live via Buffer; Instagram shared from Telegram |
| I | `/app/` at phone width with real data (Playwright) | web | P2 | S | Sonnet | U2, S | no horizontal scroll at 375 px |
| H | API SQL tests against a real Postgres | infra | P2 | M | Sonnet | – | runs in `lab.ps1 test` |

### 🔍 Research

| # | Title | Scope · labels | P | Size | Model | Blocked by | Done when |
|---|---|---|---|---|---|---|---|
| J | Spike: are SearXNG headlines enough, or add one free source (inside SearXNG only) | autopilot · spike | P1 | S | Fable | E | written decision in the issue |
| K | Cache trend headlines daily and show the source link on each draft | autopilot | P1 | S | Sonnet | J | link visible on the review card |
| L1 | Spec: bilingual brands (ar, en), copy adapted per audience, not translated | autopilot · spike | P1 | S | Fable | E | spec + prompt examples |
| L2 | Build: `languages` per brand, Arabic copy | autopilot | P1 | M | Sonnet | L1 | AR + EN drafts for one brand |
| L3 | Build: RTL-safe designs (fonts, alignment, contrast QC) | autopilot | P1 | M | Sonnet (Fable reviews visuals) | L1 | AR carousel passes QC |

### 📊 Learn

| # | Title | Scope · labels | P | Size | Model | Blocked by | Done when |
|---|---|---|---|---|---|---|---|
| Y | Spike: free metrics source (Buffer stats vs Metricool free vs manual). Handed-off posts have no network id | analytics · spike | P1 | S | Fable | E | decision + which metrics actually exist |
| M | Nightly read-only metrics pull into Postgres | analytics | P1 | M | Sonnet | Y | restore drill still passes |
| N | Home "last 7 days": only the metrics Y confirmed | web · analytics | P1 | S | Sonnet | M | numbers match the source |
| O | Add engagement lines to the existing weekly report | analytics | P2 | S | Sonnet | M | Sunday report shows them |
| P1 | Spec: what turns a top or bottom post into a lesson | autopilot · spike | P2 | S | Fable | M | rule written |
| P2 | Build: automatic lessons from results | autopilot | P2 | M | Sonnet | P1 | notes appear, owner can delete |

### 🎨 CreatorOS UI (runs alongside Go-live)

| # | Title | Scope · labels | P | Size | Model | Blocked by | Done when |
|---|---|---|---|---|---|---|---|
| U0 | Spec: map the 2 designs onto the 6 screens, tokens from creatoros `DESIGN.md`, which cards hide without data | web · spike | P0 | S | Fable | – | screen-by-screen spec in the issue |
| U1 | Theme + shell: dark/light tokens, sidebar, top bar, Pause AI button (shadcn) | web | P0 | M | Sonnet | U0 | both themes pass contrast; 375 px works |
| U2 | Command Center: next-step headline, autopilot status, pipeline strip, upcoming approvals, what worked | web | P0 | M | Sonnet (Fable UX review) | U1 | only real data; each journey state shows one line + one button |
| U3 | Pause AI: global runtime flag in the DB, instant, no recreate | autopilot · safety | P0 | S | Opus | – | button stops autopilot and dispatch within one tick |
| U6 | Publish: merge Review + Pipeline into one board (Ideation → Review → Scheduled → Posted) | web | P1 | M | Sonnet | U1 | old routes redirect |
| U4 | Discover: opportunities with a 0–100 score + source link | web | P1 | S | Sonnet | U1, K | score explained on hover |
| U5 | Intelligence: what worked + lessons | web | P1 | S | Sonnet | U1, M | numbers match the metrics table |

### 🤖 Autopilot (posting without a tap)

| # | Title | Scope · labels | P | Size | Model | Blocked by | Done when |
|---|---|---|---|---|---|---|---|
| Z0 | Owner: amend AGENTS.md "Spend and publishing" to allow guarded Autopilot per brand | human · safety | P0 | S | Human | E | owner's commit |
| Z1 | Spec: guards for Autopilot (quality bar, caps, cancel window, auto-pause triggers) | autopilot · safety · spike | P0 | S | Fable | Z0 | spec reviewed by owner |
| Z2 | Autonomy slider per brand: Manual · Assist · Approve · Autopilot (replaces Off / Test run / On) | web · autopilot | P0 | M | Opus | U1, Z1 | old states migrate 1:1 |
| Z3 | Auto-approve gate: judge score, vision pass, facts-only check, no duplicate; otherwise the post goes to Review | autopilot · safety | P0 | M | Opus | Z1 | a failed gate never posts |
| Z4 | Cancel window: Telegram "Cancel" ≥ 30 min before the slot, daily cap per brand, text networks first | publishing · safety | P0 | M | Opus | Z3 | a cancelled post never goes out |
| Z5 | Auto-pause on a failed post or 2 rejects in a row; alert on Command Center + Telegram | autopilot · safety | P0 | S | Opus | Z3, U3 | trips in the test, needs a human to resume |

### 🧰 Ops

| # | Title | P | Model | Note |
|---|---|---|---|---|
| F | LiteLLM budget guard, following the AGENTS sequence (DB + `DATABASE_URL`, restart, `max_budget`, one key) | P2 | Opus | only before a paid lane; the restart needs the owner's ask |
| Q | Decide on a comments / DM inbox within the one-tool rule | P2 | Fable | decision only, no service |
| R | README "Open work" links to the Project | P2 | Haiku | README items 4, 6, 7 stay in README |

Not doing: Postiz, Hermes, Metabase, ComfyUI (6 GB GPU), Higgsfield/fal (paid), TikTok, YouTube and Snapchat
(owner-only), a separate CreatorOS app, fake or sample numbers, n8n triggers for autopilot, and BRAND.md (brand data lives in the DB plan).

## 4. Rules every issue carries

- Nothing publishes without the owner's explicit yes, except brands on Autopilot after the 🤖 Autopilot epic ships. Live proof (E) is owner-triggered.
- Any `.env` change requires a recreate, which only happens when the owner asks, after a clean `lab.ps1 lint` and a clean `compose config --quiet`.
- Secrets are never printed and never put in URLs. The G ping URL stays in `D:\lab-data\exports`.
- Never run `lab.ps1 test full` while live, until #3 is closed.
- A new container gets the full "New service" checklist; none is planned.

## 5. Created (2026-11-29)

Project: https://github.com/users/xb3sox/projects/18 (Backlog · Board · Needs me).
Epics: #4 🚀 · #5 🎨 · #6 🔍 · #7 📊 · #8 🤖 · #9 🧰.

Plan letter → issue: 3 #3, G #10, B #11, C #12, D #13, T #14, S #15, X #16, W #17, E #18, I #19, J #20, K #21, L1 #22, L2 #23, L3 #24, Y #25, M #26, N #27, O #28, P1 #29, P2 #30, U0 #31, U1 #32, U2 #33, U3 #34, U6 #35, U4 #36, U5 #37, Z0 #38, Z1 #39, Z2 #40, Z3 #41, Z4 #42, Z5 #43, H #44, F #45, Q #46, R #47.

The GitHub issues are now the source of truth; this doc is the why.

## 6. For coding agents

1. Pick work: `gh issue list -R xb3sox/lab -l agent-ready --state open`. Start with the highest Priority (P0 first).
   Never pick an issue labelled `human`, or one whose project Status is **Blocked**.
2. Read `AGENTS.md`, then the issue (Goal · Acceptance · Files · Verify · Notes). Use the model named in Notes.
3. Work on branch `feat/<n>-slug` (or `fix/`, `chore/`), open one PR with `Closes #n`, and fill in the PR template.
4. Where to run:
   - `safety` issues run on this PC, where `lab.ps1 test` works.
   - Other issues can run anywhere `pytest` and `npm --prefix apps/factory-web test` run.
5. When the PR merges, unblock what it was holding up. For each issue it blocked whose blockers are now all closed:
   - set Status to Todo
   - add `agent-ready`, unless the issue is labelled `human`
6. Never merge your own PR, restart containers, or publish. The owner merges.
