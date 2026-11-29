import { useMemo } from 'react'
import { Columns3 } from 'lucide-react'
import { api } from '@/lib/api'
import { useResource, useTitle } from '@/lib/hooks'
import { timeAgo } from '@/lib/format'
import type { ContentRow, ContentStatus } from '@/lib/types'
import { Page, TopBar } from '@/components/layout/AppShell'
import { BrandBadge, EmptyState, ErrorState, NetworkBadge } from '@/components/common'
import { Card } from '@/components/ui/card'
import { Skeleton } from '@/components/ui/skeleton'

type PipelineStage = ContentStatus | 'handed_off'

const COLUMNS: { status: PipelineStage; label: string; hint: string }[] = [
  { status: 'ideation', label: 'Ideas', hint: 'drafted, not ready' },
  { status: 'producing', label: 'Being made', hint: 'visuals in progress' },
  { status: 'review', label: 'Waiting for you', hint: 'approve in Review' },
  { status: 'scheduled', label: 'Scheduled', hint: 'queued to post' },
  { status: 'handed_off', label: 'Sent to you to share', hint: 'waiting for you to share' },
  { status: 'published', label: 'Posted', hint: 'live' },
]

export default function PipelinePage() {
  useTitle('Pipeline')
  const content = useResource(api.content)
  const brands = useResource(api.brands)
  const brandById = useMemo(() => new Map((brands.data ?? []).map((b) => [b.id, b])), [brands.data])
  const grouped = useMemo(() => {
    const m = new Map<PipelineStage, ContentRow[]>()
    for (const row of content.data ?? []) {
      const stage = row.stage ?? row.status
      m.set(stage, [...(m.get(stage) ?? []), row])
    }
    return m
  }, [content.data])

  return (
    <>
      <TopBar title="Pipeline" subtitle="Where every post is, from idea to live. Newest 50." />
      <Page className="max-w-none xl:max-w-[1400px]">
        {content.error && !content.data ? (
          <ErrorState message={content.error.message} onRetry={content.reload} />
        ) : !content.data ? (
          <div className="grid gap-4 md:grid-cols-3 xl:grid-cols-6">
            {COLUMNS.map((c) => <Skeleton key={c.status} className="h-96 rounded-xl" />)}
          </div>
        ) : content.data.length === 0 ? (
          <EmptyState icon={Columns3} title="Nothing in the pipeline yet">
            Turn on autopilot for a brand, or make a design, and posts show up here.
          </EmptyState>
        ) : (
          <div className="-mx-4 overflow-x-auto px-4 pb-2 sm:mx-0 sm:px-0">
            <div className="grid min-w-[1080px] grid-cols-6 gap-3">
              {COLUMNS.map((c) => {
                const rows = grouped.get(c.status) ?? []
                return (
                  <section key={c.status} aria-labelledby={`col-${c.status}`} className="flex flex-col rounded-xl bg-muted/50 p-2">
                    <header className="flex items-baseline justify-between px-2 pt-1 pb-2.5">
                      <h2 id={`col-${c.status}`} className="text-[13px] font-semibold">{c.label}</h2>
                      <span className="text-xs text-muted-foreground tabular-nums">{rows.length}</span>
                    </header>
                    <ul className="grid gap-2">
                      {rows.length === 0 && <li className="px-2 pb-2 text-xs text-muted-foreground">{c.hint}</li>}
                      {rows.map((r) => {
                        const b = r.brand_id != null ? brandById.get(r.brand_id) : undefined
                        return (
                          <li key={r.content_version_id}>
                            <Card className="gap-2 px-3 py-3 shadow-none">
                              <p className="line-clamp-2 text-[13px] leading-snug font-medium">{r.title.replace(/\*/g, '') || 'Untitled'}</p>
                              <div className="flex flex-wrap items-center gap-1">
                                <BrandBadge name={b?.name ?? null} accent={b?.kit?.accent} />
                                <NetworkBadge network={r.channel || null} />
                              </div>
                              <p className="text-[11px] text-muted-foreground">{timeAgo(r.updated_at ?? r.created_at)}</p>
                            </Card>
                          </li>
                        )
                      })}
                    </ul>
                  </section>
                )
              })}
            </div>
          </div>
        )}
      </Page>
    </>
  )
}
