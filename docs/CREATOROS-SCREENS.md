# CreatorOS screen specification

CreatorOS is the existing factory web app at `/app/`. The light concept establishes the navigation, pipeline strip, and recent activity. The dark concept contributes the top opportunity, evidence, and upcoming work. The supported shell has six destinations. Both themes use the same order and content.

The dark tokens below come from `creatoros/docs/DESIGN.md`. The light values are proposed counterparts for this issue. The concepts are layout references. The app displays workspace data and controls available through the lab.

## Screens

| Screen and route | Reuse | First view and main action |
| --- | --- | --- |
| Command Center · `/app/` | Home and `GET /api/home` | Put the next decision first, followed by the actual autopilot state, pipeline totals, and upcoming approvals. Bring in one source-backed opportunity and one sourced What Worked item when available. The existing publishing issues are visible near the next decision when their API is available. |
| Discover · `/app/discover` | Existing trend ingestion and Create entry point | List available opportunities with their source and observation time. A scored item shows its 0–100 score and a plain-language explanation that is available from keyboard and touch. **Create post** seeds an editable draft from that source. Omit the Command Center preview until a real opportunity exists. |
| Create · `/app/create` | Design and Assets | Keep the editor and its preview side by side on desktop. Stack them on narrow screens. Put Assets inside Create so the user can select existing media. **Save draft** preserves the current brand, channel, and draft changes. Use the existing review flow when the draft is ready. |
| Publish · `/app/publish` | Review and Pipeline | Show Ideation, Review, Scheduled, and Posted in order. Keep the existing review controls, reason capture, and keyboard behavior. Keep counts aligned with the displayed stage. Label Telegram deliveries **Sent to you to share** and exclude them from Posted totals. Practice drafts offer feedback, and unknown deliveries require reconciliation. |
| Intelligence · `/app/intelligence` | Lessons from Brands and verified metrics when available | Start with editable Lessons. When verified metrics arrive, add What Worked with platform, date range, source, and last update. Label imported figures and suppress comparisons when either period is missing. |
| Settings · `/app/settings` | Brands editor and existing theme preference | Select the brand and edit channel mappings, voice, facts, and the existing autonomy settings. **Save brand** validates the whole form. Show connected states from actual channel data. Present only modes that are implemented and permitted by the owner's publishing rules. |

Keep existing SPA bookmarks working. Map `/app/design` and `/app/assets` to the corresponding Create views, `/app/review` and `/app/pipeline` to the corresponding Publish views, and `/app/brands` to Settings. Use URL state for the secondary views so refresh and browser Back preserve the user's place. Keep backend routes and auth in place.

### Command Center next decision

Show one headline and one primary action. An actionable approval or practice feedback takes priority once a brand and its channels are configured.

| State | Headline | Primary action |
| --- | --- | --- |
| No brand | Add your first brand | Open Settings to create a brand |
| Brand needs a channel | Choose an account for your brand | Open that brand's channel settings |
| Review decisions waiting | N posts need a decision | Open the pending Review view |
| Practice feedback waiting | Practice drafts are ready for feedback | Open the practice drafts in Review |
| Practice mode with nothing waiting | Your brand is in practice mode | Open that brand’s practice settings |
| Live and ready with nothing waiting | Create your next post | Open Create for the brand |

Show **Pause AI** only when the persistent pause control is available. Surface the current state in text, and require confirmation to resume because due approved posts may send. The approval requirement follows `AGENTS.md`.

The current Run Autopilot action can run every enabled brand. A brand-specific practice action needs a scoped backend entry point before the Command Center offers it.

### Data-dependent cards

| Concept element | Visibility rule |
| --- | --- |
| Revenue and conversion | Hide until a connected or imported source provides values with a date range, currency where applicable, and defined attribution. |
| Followers and Reach | Hide until a source provides the metric for the selected scope. Show change only when a comparable prior period exists. |
| Engage | Hide comments and DMs until an approved connection reads that platform's inbox. Keep Engage outside the six top-level destinations. |
| Audience | Hide audience growth, demographics, and segments until sourced aggregates exist for the selected scope. |
| Platform Performance and What Worked | Hide unsupported metrics and inferred performance claims. Keep manually recorded lessons available. |

A returned zero is a value. Missing, disconnected, failed, and loading data have distinct states. Use skeletons for active loads and show an inline retry when an existing source fails. Use real post previews and preserve their aspect ratios.

## Theme tokens

| Semantic token | Dark, from DESIGN.md | Light, proposed |
| --- | --- | --- |
| Primary action | `#7C3AED` | `#6D28D9` |
| Primary hover | `#6D28D9` | `#5B21B6` |
| Primary active | `#5B21B6` | `#4C1D95` |
| On primary | `#FFFFFF` | `#FFFFFF` |
| Link and selected foreground | `#C4B5FD` | `#5B21B6` |
| Background | `#0B1020` | `#F8FAFC` |
| Surface | `#151D30` | `#FFFFFF` |
| Raised surface | `#202B42` | `#F1F5F9` |
| Text | `#F8FAFC` | `#0F172A` |
| Muted text | `#CBD5E1` | `#475569` |
| Success | `#86EFAC` | `#166534` |
| Warning | `#FDE68A` | `#854D0E` |
| Error | `#FDA4AF` | `#9F1239` |
| Interactive border | `#64748B` | `#64748B` |
| Interactive border on raised surface | `#718198` (proposed contrast adjustment) | `#64748B` |
| Focus | `#C4B5FD` | `#6D28D9` |

Use system UI with 32 px/700 page titles, 24 px/600 section headings, 16 px body text, and 14 px/600 controls. Use 8/12/16 px radii for inputs, buttons, and cards, and a pill radius for badges. Use the 4/8/16/24/32 px spacing scale, 44 px controls, 20 px icons, 1 px borders, and a 3 px focus ring with 2 px offset. Color supports an explicit state label.

Use the adjusted dark outline on raised surfaces. The source outline is 2.97:1 against `#202B42`, just below the 3:1 target for interactive boundaries. Verify the rendered combinations in #32.

At 1024 px, use a 240 px navigation rail and cap content at 1440 px. At 768–1023 px, use a drawer and two-column cards. Below 768 px, use one column, 16 px page padding, and full-width primary actions. Wide boards and tables scroll in their own labelled regions. Check 375 and 320 CSS pixels, both themes, keyboard focus, and reduced motion. Default to dark for a new workspace session and persist the user's theme choice.
