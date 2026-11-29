import { useCallback, useEffect, useMemo, useRef, useState } from 'react'
import { Link } from 'react-router'
import { toast } from 'sonner'
import { CheckCheck, Info, Palette, RotateCw } from 'lucide-react'
import { ApiError, api } from '@/lib/api'
import { useResource, useTitle } from '@/lib/hooks'
import { useReviewQueue } from '@/lib/reviewQueue'
import type { ReviewItem } from '@/lib/types'
import { cn } from '@/lib/utils'
import { Page, TopBar } from '@/components/layout/AppShell'
import { DataAlert, EmptyState, ErrorState, errorList } from '@/components/common'
import { Kbd, KbdGroup } from '@/components/ui/kbd'
import { Alert, AlertDescription } from '@/components/ui/alert'
import {
  AlertDialog, AlertDialogAction, AlertDialogCancel, AlertDialogContent, AlertDialogDescription,
  AlertDialogFooter, AlertDialogHeader, AlertDialogTitle,
} from '@/components/ui/alert-dialog'
import { Button } from '@/components/ui/button'
import { Skeleton } from '@/components/ui/skeleton'
import { Tabs, TabsList, TabsTrigger } from '@/components/ui/tabs'
import { ReviewCard } from './review/ReviewCard'
import { brandsOf, filterCounts, matches, move, type ReviewFilter } from './review/logic'

function isTyping(el: EventTarget | null): boolean {
  if (!(el instanceof HTMLElement)) return false
  return el.isContentEditable || ['INPUT', 'TEXTAREA', 'SELECT'].includes(el.tagName)
}

const DONE_TEXT: Record<ReviewItem['kind'], { ok: string; no: string }> = {
  content: { ok: 'It goes into the next free posting slot.', no: 'It will not be posted.' },
  asset: { ok: 'The image can now be used in posts.', no: 'The image will not be used.' },
  draft: { ok: 'The text can now be used in posts.', no: 'The text will not be used.' },
}

const KIND_NOUN: Record<ReviewItem['kind'], string> = { content: 'post', asset: 'image', draft: 'text' }

/** The server may or may not have recorded the decision: no answer (network, timeout) or a 5xx. */
function isAmbiguous(e: unknown): boolean {
  return e instanceof ApiError ? e.status === 0 || e.status >= 500 : true
}

type Pending = Record<string, 'approve' | 'reject'>

export function ReviewQueueView({
  items,
  setItems,
  accents = {},
  total,
  hasMore = false,
  incomplete = false,
  onRefresh,
  compact = false,
}: {
  items: ReviewItem[]
  setItems: (fn: (prev: ReviewItem[]) => ReviewItem[]) => void
  accents?: Record<string, string | null | undefined>
  /** Everything waiting, when more than `items` is listed. */
  total?: number
  hasMore?: boolean
  /** Some sources failed to load, so an empty list is not "all clear". */
  incomplete?: boolean
  /** Refetch the queue (used when a decision's outcome is unknown). */
  onRefresh?: () => void
  /** Embedded (Home): no filter tabs or shortcut hints, just the cards. */
  compact?: boolean
}) {
  const [chosen, setFilter] = useState<ReviewFilter>('all')
  const [active, setActive] = useState(0)
  const [rejecting, setRejecting] = useState<string | null>(null)
  const [confirming, setConfirming] = useState<ReviewItem | null>(null)
  const [pending, setPending] = useState<Pending>({})
  const inFlight = useRef(new Set<string>())
  const refs = useRef(new Map<string, HTMLElement>())

  const brands = useMemo(() => brandsOf(items), [items])
  const counts = useMemo(() => filterCounts(items), [items])
  // A brand tab whose last item was decided falls back to All.
  const filter: ReviewFilter = chosen.startsWith('brand:') && !counts[chosen] ? 'all' : chosen
  const visible = useMemo(() => items.filter((i) => matches(i, filter)), [items, filter])
  const current = visible[Math.min(active, Math.max(visible.length - 1, 0))]

  // The card stays (locked) until the server answers; it leaves the queue only on success.
  const decide = useCallback(
    async (item: ReviewItem, approve: boolean, note = '') => {
      if (inFlight.current.has(item.key)) return
      inFlight.current.add(item.key)
      const visibleAt = visible.findIndex((i) => i.key === item.key)
      setRejecting(null)
      setPending((p) => ({ ...p, [item.key]: approve ? 'approve' : 'reject' }))
      const name = item.title ? `“${item.title.replace(/\*/g, '')}”` : 'it'
      try {
        await api.decide(item, approve, note)
        const nextKey = (visible[visibleAt + 1] ?? visible[visibleAt - 1])?.key
        const focusWasHere =
          !!refs.current.get(item.key)?.contains(document.activeElement) || document.activeElement === document.body
        setItems((prev) => prev.filter((i) => i.key !== item.key))
        if (focusWasHere) {
          requestAnimationFrame(() => {
            const el = nextKey ? refs.current.get(nextKey) : document.getElementById('review-heading')
            el?.focus({ preventScroll: true })
          })
        }
        setActive((a) => (visibleAt >= 0 && a > visibleAt ? a - 1 : a))
        toast.success(item.practice ? 'Practice feedback saved.' : approve ? `Approved ${name}.` : `Rejected ${name}.`, {
          description: item.practice ? undefined : approve ? DONE_TEXT[item.kind].ok : DONE_TEXT[item.kind].no,
        })
      } catch (e) {
        if (isAmbiguous(e)) {
          onRefresh?.()
          toast.error('Could not confirm — refreshed the list', {
            description: `${approve ? 'Approving' : 'Rejecting'} ${name} may or may not have gone through. Check the list before trying again.`,
          })
        } else {
          toast.error(item.practice ? 'Could not save feedback.' : approve ? 'Could not approve it.' : 'Could not reject it.', {
            description: `${(e as Error).message} It is still in the queue.`,
          })
        }
      } finally {
        inFlight.current.delete(item.key)
        setPending((p) => {
          const rest = { ...p }
          delete rest[item.key]
          return rest
        })
      }
    },
    [visible, setItems, onRefresh],
  )

  useEffect(() => {
    function onKey(e: KeyboardEvent) {
      if (e.defaultPrevented || e.metaKey || e.ctrlKey || e.altKey || isTyping(e.target)) return
      if (document.querySelector('[role="dialog"], [role="alertdialog"]')) return
      const t = e.target
      const inQueue = t === document.body || (t instanceof HTMLElement && !!t.closest('[data-review-queue]'))
      if (!inQueue) return
      const k = e.key.toLowerCase()
      if (k === 'j' || k === 'k') {
        e.preventDefault()
        const next = move(active, k === 'j' ? 1 : -1, visible.length)
        setActive(next)
        const el = refs.current.get(visible[next]?.key ?? '')
        el?.focus({ preventScroll: true })
        el?.scrollIntoView({ block: 'nearest', behavior: 'smooth' })
      } else if (k === 'a' && current && !current.practice && !pending[current.key]) {
        // Approving can schedule a post, so the shortcut asks first; the Approve button does not.
        e.preventDefault()
        setConfirming(current)
      } else if (k === 'r' && current && !pending[current.key]) {
        e.preventDefault()
        setRejecting(current.key)
      }
    }
    window.addEventListener('keydown', onKey)
    return () => window.removeEventListener('keydown', onKey)
  }, [active, visible, current, pending])

  if (!items.length && incomplete) return null
  if (!items.length) {
    return (
      <EmptyState
        icon={CheckCheck}
        title="All clear"
        className="mx-auto max-w-2xl py-20"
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
      <p id="review-heading" tabIndex={-1} className="sr-only">Waiting for review</p>
      <div className={cn('mb-5 flex flex-col gap-3 sm:flex-row sm:items-center sm:justify-between', compact && 'hidden')}>
        {brands.length > 1 ? (
          <Tabs value={filter} onValueChange={(v) => { setFilter(v as ReviewFilter); setActive(0) }}>
            <div className="-mx-4 overflow-x-auto overflow-y-hidden scrollbar-none px-4 sm:mx-0 sm:px-0">
              <TabsList aria-label="Show brand">
                <TabsTrigger value="all">All <span className="tabular-nums opacity-60">{counts.all}</span></TabsTrigger>
                {brands.map((b) => (
                  <TabsTrigger key={b} value={`brand:${b}`}>
                    {b} <span className="tabular-nums opacity-60">{counts[`brand:${b}`]}</span>
                  </TabsTrigger>
                ))}
              </TabsList>
            </div>
          </Tabs>
        ) : (
          <span />
        )}
        <p className="hidden items-center gap-1.5 text-xs text-muted-foreground lg:flex" aria-hidden="true">
          <KbdGroup><Kbd>J</Kbd><Kbd>K</Kbd></KbdGroup> move <span className="mx-1">·</span> <Kbd>A</Kbd> approve{' '}
          <span className="mx-1">·</span> <Kbd>R</Kbd> reject
        </p>
      </div>
      <p className="sr-only">Keyboard: J and K move between posts, A asks to approve, R opens reject.</p>
      {hasMore && total != null && (
        <Alert className="mb-4" role="status">
          <Info aria-hidden="true" />
          <AlertDescription>
            <p>
              Showing {items.length} of {total}. Approve or reject some to see more.
            </p>
          </AlertDescription>
        </Alert>
      )}

      {visible.length === 0 ? (
        <p className="rounded-xl border border-dashed px-4 py-10 text-center text-muted-foreground">Nothing in this view.</p>
      ) : (
        <ul className="grid gap-4" aria-label="Waiting for review" data-review-queue="">
          {visible.map((item, i) => (
            <li key={item.key}>
              <ReviewCard
                ref={(el) => {
                  if (el) refs.current.set(item.key, el)
                  else refs.current.delete(item.key)
                }}
                item={item}
                accent={item.brand ? accents[item.brand] : null}
                active={i === Math.min(active, visible.length - 1)}
                rejectOpen={rejecting === item.key}
                pending={pending[item.key]}
                onRejectOpenChange={(o) => setRejecting(o ? item.key : null)}
                onActivate={() => setActive(i)}
                onApprove={() => void decide(item, true)}
                onReject={(note) => void decide(item, false, note)}
              />
            </li>
          ))}
        </ul>
      )}

      {/* One always-mounted live region, so screen readers announce when the text changes. */}
      <span role="status" className="sr-only">
        {Object.keys(pending).length ? 'Saving your decision…' : ''}
      </span>

      <AlertDialog open={!!confirming} onOpenChange={(o) => !o && setConfirming(null)}>
        <AlertDialogContent
          onOpenAutoFocus={(e) => {
            // Enter confirms: focus the action instead of Cancel.
            e.preventDefault()
            ;(e.currentTarget as HTMLElement).querySelector<HTMLElement>('[data-slot="alert-dialog-action"]')?.focus()
          }}
        >
          <AlertDialogHeader>
            <AlertDialogTitle>Approve this {confirming ? KIND_NOUN[confirming.kind] : 'item'}?</AlertDialogTitle>
            <AlertDialogDescription>
              {confirming?.title ? `“${confirming.title.replace(/\*/g, '')}”. ` : ''}
              {confirming ? DONE_TEXT[confirming.kind].ok : ''}
            </AlertDialogDescription>
          </AlertDialogHeader>
          <AlertDialogFooter>
            <AlertDialogCancel>Cancel</AlertDialogCancel>
            <AlertDialogAction
              onClick={() => {
                const it = confirming
                setConfirming(null)
                if (it) void decide(it, true)
              }}
            >
              Approve
            </AlertDialogAction>
          </AlertDialogFooter>
        </AlertDialogContent>
      </AlertDialog>
    </div>
  )
}

export default function ReviewPage() {
  useTitle('Review')
  const { queue: data, error, status, loading, refresh, setItems } = useReviewQueue()
  const brands = useResource(api.brands)

  const accents = useMemo(
    () => Object.fromEntries((brands.data ?? []).map((b) => [b.name, b.kit?.accent ?? null])),
    [brands.data],
  )

  const n = data?.total ?? 0
  const partial = !!data?.errors.length
  const subtitle = !data
    ? 'Loading…'
    : n
      ? `${n} waiting · nothing posts until you approve it`
      : partial
        ? 'Some data could not load'
        : 'Nothing waiting'
  return (
    <>
      <TopBar
        title="Review"
        subtitle={subtitle}
        actions={
          <Button variant="outline" size="sm" onClick={refresh} aria-label="Refresh the queue">
            <RotateCw className={loading ? 'animate-spin' : undefined} />
            <span className="hidden sm:inline">Refresh</span>
          </Button>
        }
      />
      <Page>
        {data && partial ? (
          <DataAlert className="mx-auto mb-4 max-w-4xl" onRetry={refresh}>
            Could not load {errorList(data.errors)}, so this is not the full queue.
          </DataAlert>
        ) : null}
        {data && status === 'error' ? (
          <DataAlert className="mx-auto mb-4 max-w-4xl" title="Could not refresh" onRetry={refresh}>
            {error?.message ?? 'Something went wrong.'} What you see may be out of date.
          </DataAlert>
        ) : null}
        {error && !data ? (
          <div className="mx-auto max-w-4xl">
            <ErrorState message={error.message} onRetry={refresh} />
          </div>
        ) : !data ? (
          <div className="mx-auto grid max-w-4xl gap-4" role="status" aria-busy="true">
            <span className="sr-only">Loading the review queue…</span>
            <Skeleton className="h-9 w-72" />
            {Array.from({ length: 3 }, (_, i) => (
              <Skeleton key={i} className="h-72 rounded-xl" />
            ))}
          </div>
        ) : (
          <ReviewQueueView
            items={data.items}
            setItems={setItems}
            accents={accents}
            total={data.total}
            hasMore={data.has_more}
            incomplete={partial}
            onRefresh={refresh}
          />
        )}
      </Page>
    </>
  )
}
