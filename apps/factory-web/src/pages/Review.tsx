import { useCallback, useEffect, useMemo, useRef, useState } from 'react'
import { Link } from 'react-router'
import { toast } from 'sonner'
import { CheckCheck, Palette, RotateCw } from 'lucide-react'
import { api } from '@/lib/api'
import { useResource, useTitle } from '@/lib/hooks'
import type { ReviewItem } from '@/lib/types'
import { Page, TopBar, useReviewCount } from '@/components/layout/AppShell'
import { EmptyState, ErrorState, Kbd } from '@/components/common'
import { Button } from '@/components/ui/button'
import { Skeleton } from '@/components/ui/skeleton'
import { Tabs, TabsList, TabsTrigger } from '@/components/ui/tabs'
import { ReviewCard } from './review/ReviewCard'
import { brandsOf, filterCounts, indexAfterRemoval, matches, move, restore, type ReviewFilter } from './review/logic'

function isTyping(el: EventTarget | null): boolean {
  if (!(el instanceof HTMLElement)) return false
  return el.isContentEditable || ['INPUT', 'TEXTAREA', 'SELECT'].includes(el.tagName)
}

const DONE_TEXT: Record<ReviewItem['kind'], { ok: string; no: string }> = {
  content: { ok: 'It goes into the next free posting slot.', no: 'It will not be posted.' },
  asset: { ok: 'The image can now be used in posts.', no: 'The image will not be used.' },
  draft: { ok: 'The text can now be used in posts.', no: 'The text will not be used.' },
}

export function ReviewQueueView({
  items,
  setItems,
  accents = {},
}: {
  items: ReviewItem[]
  setItems: (fn: (prev: ReviewItem[]) => ReviewItem[]) => void
  accents?: Record<string, string | null | undefined>
}) {
  const [chosen, setFilter] = useState<ReviewFilter>('all')
  const [active, setActive] = useState(0)
  const [rejecting, setRejecting] = useState<string | null>(null)
  const refs = useRef(new Map<string, HTMLElement>())

  const brands = useMemo(() => brandsOf(items), [items])
  const counts = useMemo(() => filterCounts(items), [items])
  // A brand tab whose last item was decided falls back to All.
  const filter: ReviewFilter = chosen.startsWith('brand:') && !counts[chosen] ? 'all' : chosen
  const visible = useMemo(() => items.filter((i) => matches(i, filter)), [items, filter])
  const current = visible[Math.min(active, Math.max(visible.length - 1, 0))]

  const decide = useCallback(
    async (item: ReviewItem, approve: boolean, note = '') => {
      const at = items.findIndex((i) => i.key === item.key)
      const visibleAt = visible.findIndex((i) => i.key === item.key)
      setRejecting(null)
      setItems((prev) => prev.filter((i) => i.key !== item.key))
      setActive(indexAfterRemoval(visibleAt, visible.length - 1))
      const name = item.title ? `“${item.title.replace(/\*/g, '')}”` : 'it'
      try {
        await api.decide(item, approve, note)
        toast.success(approve ? `Approved ${name}.` : `Rejected ${name}.`, {
          description: approve ? DONE_TEXT[item.kind].ok : DONE_TEXT[item.kind].no,
        })
      } catch (e) {
        setItems((prev) => restore(prev, item, at))
        toast.error(approve ? 'Could not approve it.' : 'Could not reject it.', {
          description: `${(e as Error).message} It is back in the queue.`,
        })
      }
    },
    [items, visible, setItems],
  )

  useEffect(() => {
    function onKey(e: KeyboardEvent) {
      if (e.defaultPrevented || e.metaKey || e.ctrlKey || e.altKey || isTyping(e.target)) return
      if (document.querySelector('[role="dialog"], [role="alertdialog"]')) return
      const k = e.key.toLowerCase()
      if (k === 'j' || k === 'k') {
        e.preventDefault()
        const next = move(active, k === 'j' ? 1 : -1, visible.length)
        setActive(next)
        const el = refs.current.get(visible[next]?.key ?? '')
        el?.scrollIntoView({ block: 'nearest', behavior: 'smooth' })
      } else if (k === 'a' && current) {
        e.preventDefault()
        void decide(current, true)
      } else if (k === 'r' && current) {
        e.preventDefault()
        setRejecting(current.key)
      }
    }
    window.addEventListener('keydown', onKey)
    return () => window.removeEventListener('keydown', onKey)
  }, [active, visible, current, decide])

  if (!items.length) {
    return (
      <EmptyState
        icon={CheckCheck}
        title="All clear"
        className="mx-auto max-w-2xl animate-in fade-in py-20"
        action={
          <Button variant="outline" asChild>
            <Link to="/design">
              <Palette /> Make a design
            </Link>
          </Button>
        }
      >
        Nothing is waiting for you. New posts from autopilot and new designs land here first, and nothing goes out
        until you approve it.
      </EmptyState>
    )
  }

  return (
    <div className="mx-auto max-w-4xl">
      <div className="mb-5 flex flex-col gap-3 sm:flex-row sm:items-center sm:justify-between">
        <Tabs value={filter} onValueChange={(v) => { setFilter(v as ReviewFilter); setActive(0) }}>
          <div className="-mx-4 overflow-x-auto px-4 sm:mx-0 sm:px-0">
            <TabsList aria-label="Show">
              <TabsTrigger value="all">All <span className="text-muted-foreground tabular-nums">{counts.all}</span></TabsTrigger>
              <TabsTrigger value="design" disabled={!counts.design}>Designs <span className="text-muted-foreground tabular-nums">{counts.design}</span></TabsTrigger>
              <TabsTrigger value="text" disabled={!counts.text}>Text <span className="text-muted-foreground tabular-nums">{counts.text}</span></TabsTrigger>
              {brands.map((b) => (
                <TabsTrigger key={b} value={`brand:${b}`}>
                  {b} <span className="text-muted-foreground tabular-nums">{counts[`brand:${b}`]}</span>
                </TabsTrigger>
              ))}
            </TabsList>
          </div>
        </Tabs>
        <p className="hidden items-center gap-1.5 text-xs text-muted-foreground lg:flex" aria-hidden="true">
          <Kbd>J</Kbd><Kbd>K</Kbd> move <span className="mx-1">·</span> <Kbd>A</Kbd> approve <span className="mx-1">·</span> <Kbd>R</Kbd> reject
        </p>
      </div>
      <p className="sr-only">Keyboard: J and K move between posts, A approves, R opens reject.</p>

      {visible.length === 0 ? (
        <p className="rounded-xl border border-dashed px-4 py-10 text-center text-muted-foreground">Nothing in this view.</p>
      ) : (
        <ul className="grid gap-4" aria-label="Waiting for review">
          {visible.map((item, i) => (
            <li key={item.key} className="animate-in fade-in slide-in-from-bottom-1 duration-200">
              <ReviewCard
                ref={(el) => {
                  if (el) refs.current.set(item.key, el)
                  else refs.current.delete(item.key)
                }}
                item={item}
                accent={item.brand ? accents[item.brand] : null}
                active={i === Math.min(active, visible.length - 1)}
                rejectOpen={rejecting === item.key}
                onRejectOpenChange={(o) => setRejecting(o ? item.key : null)}
                onActivate={() => setActive(i)}
                onApprove={() => void decide(item, true)}
                onReject={(note) => void decide(item, false, note)}
              />
            </li>
          ))}
        </ul>
      )}
    </div>
  )
}

export default function ReviewPage() {
  useTitle('Review')
  const queue = useResource(api.review)
  const brands = useResource(api.brands)
  const { setCount } = useReviewCount()
  const items = queue.data?.items

  useEffect(() => {
    if (items) setCount(items.length)
  }, [items, setCount])

  const accents = useMemo(
    () => Object.fromEntries((brands.data ?? []).map((b) => [b.name, b.kit?.accent ?? null])),
    [brands.data],
  )
  const setItems = useCallback(
    (fn: (prev: ReviewItem[]) => ReviewItem[]) =>
      queue.setData((prev) => (prev ? { ...prev, items: fn(prev.items) } : prev)),
    [queue],
  )

  const n = items?.length ?? 0
  return (
    <>
      <TopBar
        title="Review"
        subtitle={items ? (n ? `${n} waiting · nothing posts until you approve it` : 'Nothing waiting') : 'Loading…'}
        actions={
          <Button variant="outline" size="sm" onClick={queue.reload} aria-label="Refresh the queue">
            <RotateCw className={queue.loading ? 'animate-spin' : undefined} />
            <span className="hidden sm:inline">Refresh</span>
          </Button>
        }
      />
      <Page>
        {queue.data?.failed.length ? (
          <div className="mx-auto mb-4 max-w-4xl">
            <ErrorState message={`Some items could not be loaded (${queue.data.failed.join(', ')}). What you see is not the full queue.`} onRetry={queue.reload} />
          </div>
        ) : null}
        {queue.error && !queue.data ? (
          <div className="mx-auto max-w-4xl">
            <ErrorState message={queue.error.message} onRetry={queue.reload} />
          </div>
        ) : !queue.data ? (
          <div className="mx-auto grid max-w-4xl gap-4" aria-busy="true" aria-label="Loading">
            <Skeleton className="h-9 w-72" />
            {Array.from({ length: 3 }, (_, i) => (
              <Skeleton key={i} className="h-72 rounded-xl" />
            ))}
          </div>
        ) : (
          <ReviewQueueView items={queue.data.items} setItems={setItems} accents={accents} />
        )}
      </Page>
    </>
  )
}
