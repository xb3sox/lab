import { useState } from 'react'
import { Link } from 'react-router'
import { toast } from 'sonner'
import { ArrowRight, Bot, Inbox, Play } from 'lucide-react'
import { api } from '@/lib/api'
import { useResource, useTitle } from '@/lib/hooks'
import { money, networkLabel, timeAgo } from '@/lib/format'
import type { Activity, AutopilotReport, AutopilotState, HomeBrand, HomeData, PublicationIssue } from '@/lib/types'
import { cn } from '@/lib/utils'
import { Page, TopBar, useReviewCount } from '@/components/layout/AppShell'
import { useReviewQueue } from '@/lib/reviewQueue'
import { ReviewQueueView } from './Review'
import { BrandBadge, DataAlert, EmptyState, ErrorState, SectionTitle, errorList } from '@/components/common'
import { Button } from '@/components/ui/button'
import { Card } from '@/components/ui/card'
import { Skeleton } from '@/components/ui/skeleton'
import { Spinner } from '@/components/ui/spinner'
import {
  AlertDialog, AlertDialogAction, AlertDialogCancel, AlertDialogContent, AlertDialogDescription,
  AlertDialogFooter, AlertDialogHeader, AlertDialogTitle, AlertDialogTrigger,
} from '@/components/ui/alert-dialog'

const STATE: Record<AutopilotState, { label: string; cls: string; hint: string }> = {
  on: {
    label: 'Autopilot on',
    cls: 'text-brand-ink',
    hint: 'Makes posts on its own. Each one waits for you in Review.',
  },
  dry_run: {
    label: 'Test run',
    cls: 'text-warning',
    hint: 'Makes drafts that stay as ideas. Nothing reaches Review or posts.',
  },
  off: { label: 'Autopilot off', cls: 'text-muted-foreground', hint: 'Not making posts. Turn it on in Brands.' },
}

/** Cards shown on Home; the rest wait on the Review page. */
const HOME_CARDS = 3

const OUTCOME: Record<string, string> = { made: 'Made a post', skipped: 'Skipped', failed: 'Something went wrong' }

/** One figure in the numbers strip: label, value, and a link when there is somewhere to go. */
function Figure({ label, value, off, to }: { label: string; value: string; off?: boolean; to?: string }) {
  const shown = off ? '—' : value
  return (
    <div className="min-w-0">
      <dt className="truncate text-xs text-muted-foreground">{label}</dt>
      <dd className={cn('mt-0.5 text-lg font-semibold tracking-tight tabular-nums', off && 'text-muted-foreground')}>
        {to && !off ? (
          <Link to={to} className="rounded-sm underline-offset-4 hover:underline">
            {shown}
          </Link>
        ) : (
          shown
        )}
      </dd>
    </div>
  )
}

function n(v: number | null): string {
  return v == null ? '—' : v.toLocaleString()
}

function spendText(s: HomeData['kpis']['spend']): string {
  if (!s) return '—'
  if (s.multi) return 'Mixed'
  return money(s.minor ?? 0, s.currency ?? 'USD')
}

/** Autopilot runs for every brand at once, so there is ONE button for it, not one per brand. */
function MakePostsNow({ brands, onDone }: { brands: HomeBrand[]; onDone: () => void }) {
  const [busy, setBusy] = useState(false)
  const disabled = brands.every((b) => b.state === 'off')

  async function run() {
    setBusy(true)
    const id = toast.loading('Autopilot is working…', { description: 'This can take a few minutes.' })
    try {
      const r: AutopilotReport | null = await api.runAutopilot()
      if (r?.skipped) toast.info('Autopilot already ran a moment ago.', { id, description: 'Try again in a minute.' })
      else if (r?.paused) toast.info('Autopilot is paused for every brand.', { id })
      else {
        const made = (r?.brands ?? []).filter((b) => b.outcome === 'made').length
        toast.success(made ? `Made ${made} new post${made === 1 ? '' : 's'}.` : 'Done. No new posts this time.', {
          id,
          description: made ? 'They are waiting for you in Review.' : 'Each brand card shows why.',
        })
      }
      onDone()
    } catch (e) {
      toast.error('Autopilot did not run.', { id, description: (e as Error).message })
    } finally {
      setBusy(false)
    }
  }

  if (disabled) return null
  return (
    <AlertDialog>
      <AlertDialogTrigger asChild>
        <Button variant="outline" size="sm" disabled={busy}>
          {busy ? <Spinner role={undefined} aria-hidden="true" /> : <Play />}
          Make posts now
        </Button>
      </AlertDialogTrigger>
      <AlertDialogContent>
        <AlertDialogHeader>
          <AlertDialogTitle>Make posts now?</AlertDialogTitle>
          <AlertDialogDescription>
            Autopilot runs once for every brand that has it on. Each brand keeps its daily limit. New posts wait for
            you in Review; nothing goes out on its own. It can take a few minutes.
          </AlertDialogDescription>
        </AlertDialogHeader>
        <AlertDialogFooter>
          <AlertDialogCancel>Cancel</AlertDialogCancel>
          <AlertDialogAction onClick={run}>Make posts now</AlertDialogAction>
        </AlertDialogFooter>
      </AlertDialogContent>
    </AlertDialog>
  )
}

/** One brand per row: who, mode, pace, what waits, what happened last, and the one action. */
function BrandRow({ brand, lastRunFailed }: { brand: HomeBrand; lastRunFailed: boolean }) {
  const s = STATE[brand.state]
  const last = brand.last_run
  return (
    <li className="grid gap-x-6 gap-y-2 px-4 py-4 sm:px-5 md:grid-cols-[minmax(0,1.3fr)_minmax(0,1fr)] md:items-center">
      <div className="min-w-0">
        <div className="flex items-center gap-2">
          <BrandBadge name={brand.name} accent={brand.accent} className="text-sm font-semibold" />
          <span className={cn('shrink-0 text-xs font-medium', s.cls)} title={s.hint}>
            {s.label}
          </span>
        </div>
        <p className="mt-1 text-xs text-muted-foreground">
          {brand.per_day} a day
          {' · '}
          {brand.waiting ? (
            <Link to="/review" className="font-medium text-foreground underline-offset-4 hover:underline">
              {brand.waiting} waiting
            </Link>
          ) : (
            'none waiting'
          )}
        </p>
      </div>
      <p className="min-w-0 text-xs text-muted-foreground">
        {last ? (
          <>
            <span className="text-foreground">{OUTCOME[last.outcome] ?? last.outcome}</span>
            {' · '}
            <time dateTime={last.at ?? undefined}>{timeAgo(last.at)}</time>
            {last.detail && <span className="mt-0.5 block truncate" title={last.detail}>{last.detail}</span>}
          </>
        ) : lastRunFailed ? (
          'Last run could not load'
        ) : (
          s.hint
        )}
      </p>
    </li>
  )
}

function activityLine(a: Activity): { tone: string; text: string } {
  const title = a.title ? `“${a.title}”` : 'a post'
  if (a.type === 'approval') {
    return a.outcome === 'approved'
      ? { tone: '', text: `You approved ${title}` }
      : { tone: 'text-muted-foreground', text: `You rejected ${title}` }
  }
  if (a.type === 'publication') {
    const where = a.detail ? ` on ${networkLabel(a.detail)}` : ''
    if (a.handed_off) return { tone: '', text: `Sent to you to share: ${title}` }
    if (a.outcome === 'confirmed') return { tone: '', text: `Posted ${title}${where}` }
    if (a.outcome === 'failed') return { tone: 'text-destructive', text: `Could not post ${title}${where}` }
    return { tone: '', text: `Scheduled ${title}${where}` }
  }
  if (a.outcome === 'made') return { tone: '', text: `Autopilot made a post${a.brand ? ` for ${a.brand}` : ''}` }
  if (a.outcome === 'failed') return { tone: 'text-destructive', text: `Autopilot hit a problem${a.brand ? ` for ${a.brand}` : ''}` }
  return { tone: 'text-muted-foreground', text: `Autopilot skipped${a.brand ? ` ${a.brand}` : ''}` }
}

function ActivityList({ items, failed, onRetry }: { items: Activity[]; failed: boolean; onRetry: () => void }) {
  if (!items.length && failed) {
    return <ErrorState message="Recent activity could not load." onRetry={onRetry} />
  }
  if (!items.length) {
    return <p className="py-6 text-muted-foreground">Nothing has happened yet today.</p>
  }
  return (
    <ol className="divide-y border-y">
      {items.map((a, i) => {
        const { tone, text } = activityLine(a)
        return (
          <li key={i} className="grid grid-cols-[4.5rem_minmax(0,1fr)] gap-4 py-2.5">
            <time className="pt-px text-xs text-muted-foreground tabular-nums" dateTime={a.at ?? undefined}>
              {timeAgo(a.at)}
            </time>
            <div className="min-w-0">
              <p className={cn('truncate', tone)}>{text}</p>
              {a.type === 'autopilot' && a.detail && <p className="truncate text-xs text-muted-foreground">{a.detail}</p>}
            </div>
          </li>
        )
      })}
    </ol>
  )
}

function HomeSkeleton() {
  return (
    <div aria-busy="true" aria-label="Loading">
      <Skeleton className="h-7 w-72" />
      <Skeleton className="mt-2 h-4 w-56" />
      <Skeleton className="mt-8 h-16 w-full rounded-lg" />
      <Skeleton className="mt-10 h-48 w-full rounded-xl" />
    </div>
  )
}

export function AutomationPause() {
  const { data, error, reload, setData } = useResource(api.automationPause)
  const [saving, setSaving] = useState(false)

  async function change(paused: boolean) {
    setSaving(true)
    try {
      const next = await api.setAutomationPause(paused)
      setData(() => next)
    } catch (error) {
      toast.error(error instanceof Error ? error.message : 'Could not change automation state.')
      reload()
    } finally {
      setSaving(false)
    }
  }

  if (error) return <Button variant="outline" onClick={reload}>Retry pause status</Button>
  if (!data) return null
  if (!data.paused) {
    return <Button variant="outline" disabled={saving} onClick={() => void change(true)}>Pause AI</Button>
  }
  return (
    <AlertDialog>
      <AlertDialogTrigger asChild>
        <Button variant="outline" disabled={saving}>Resume AI</Button>
      </AlertDialogTrigger>
      <AlertDialogContent>
        <AlertDialogHeader>
          <AlertDialogTitle>Resume AI?</AlertDialogTitle>
          <AlertDialogDescription>
            Autopilot can make drafts again, and approved posts that are due can be sent.
          </AlertDialogDescription>
        </AlertDialogHeader>
        <AlertDialogFooter>
          <AlertDialogCancel>Keep paused</AlertDialogCancel>
          <AlertDialogAction onClick={() => void change(false)}>Resume automation</AlertDialogAction>
        </AlertDialogFooter>
      </AlertDialogContent>
    </AlertDialog>
  )
}

function PublicationIssueCard({ issue, onResolved, reload }: {
  issue: PublicationIssue
  onResolved: (id: string) => void
  reload: () => void
}) {
  const [busy, setBusy] = useState(false)
  const retry = issue.state === 'failed' && issue.can_retry

  async function resolve() {
    setBusy(true)
    try {
      await api.resolvePublicationIssue(issue.id, retry ? 'retry' : 'dismiss')
      onResolved(issue.id)
      toast.success(retry ? 'One retry queued.' : 'Issue dismissed.')
    } catch (error) {
      toast.error(error instanceof Error ? error.message : 'Could not update the post.')
      reload()
      setBusy(false)
    }
  }

  return (
    <Card className="gap-2 p-4">
      <h3 className="font-semibold">{issue.title || 'Untitled post'}</h3>
      <p className="text-sm text-muted-foreground">
        {issue.reason || (issue.state === 'unknown' ? 'Delivery could not be confirmed.' : 'The post failed to send.')}
        {issue.state === 'unknown' && ' Check the destination before taking further action.'}
      </p>
      <Button className="self-start" variant="outline" disabled={busy} onClick={() => void resolve()}>
        {retry ? 'Retry once' : 'Dismiss'}
      </Button>
    </Card>
  )
}

export default function HomePage() {
  useTitle('Home')
  const { data, error, loading, reload, setData } = useResource(api.home)
  const { count } = useReviewCount()
  const queue = useReviewQueue()
  const waiting = count ?? data?.kpis.waiting ?? null
  const accents = Object.fromEntries((data?.brands ?? []).map((b) => [b.name, b.accent ?? null]))
  const firstItems = queue.queue?.items.slice(0, HOME_CARDS) ?? []

  return (
    <>
      <TopBar
        title="Home"
        actions={
          <>
            <AutomationPause />
            <Button asChild>
              <Link to="/review">
                <Inbox /> Review{waiting ? ` (${waiting})` : ''}
              </Link>
            </Button>
          </>
        }
      />
      <Page>
        {error && !data ? (
          <ErrorState message={error.message} onRetry={reload} />
        ) : loading && !data ? (
          <HomeSkeleton />
        ) : data ? (
          <div>
            {data.errors.length ? (
              <DataAlert className="mb-6" onRetry={reload}>
                Could not load {errorList(data.errors)}. What you see may be incomplete.
              </DataAlert>
            ) : null}
            {!!data.publication_issues?.length && (
              <section aria-labelledby="publication-issues" className="mb-6 grid gap-3">
                <SectionTitle id="publication-issues">Publishing issues</SectionTitle>
                {data.publication_issues.map((issue) => (
                  <PublicationIssueCard key={issue.id} issue={issue} reload={reload} onResolved={(id) => {
                    setData((current) => current && {
                      ...current, publication_issues: current.publication_issues?.filter((item) => item.id !== id),
                    })
                    reload()
                  }} />
                ))}
              </section>
            )}
            <section aria-labelledby="now">
              <h2 id="now" className="text-xl font-semibold tracking-tight text-balance sm:text-2xl">
                {waiting ? (
                  <Link to="/review" className="underline decoration-brand decoration-2 underline-offset-[6px] hover:decoration-[3px]">
                    {waiting} {waiting === 1 ? 'post waits' : 'posts wait'} for your review
                  </Link>
                ) : (
                  'Nothing waits for your review'
                )}
              </h2>
              <p className="mt-1.5 text-muted-foreground">
                {data.kpis.scheduled ? `${data.kpis.scheduled} scheduled to go out.` : 'Nothing is scheduled yet.'}
              </p>
              {firstItems.length ? (
                <div className="mt-6">
                  <ReviewQueueView
                    items={firstItems}
                    setItems={queue.setItems}
                    accents={accents}
                    onRefresh={queue.refresh}
                    compact
                  />
                  {(waiting ?? 0) > firstItems.length && (
                    <Button variant="outline" className="mx-auto mt-4 flex w-fit" asChild>
                      <Link to="/review">
                        See all {waiting} in Review <ArrowRight aria-hidden="true" />
                      </Link>
                    </Button>
                  )}
                </div>
              ) : null}
            </section>

            <dl aria-label="Numbers" className="mt-8 grid grid-cols-2 gap-x-8 gap-y-4 border-y py-4 sm:flex sm:flex-wrap sm:gap-x-14">
              <Figure label="In progress" value={n(data.kpis.pipeline)} off={data.kpis.pipeline == null} to="/pipeline" />
              <Figure label="Scheduled" value={n(data.kpis.scheduled)} off={data.kpis.scheduled == null} />
              <Figure label="Published" value={n(data.kpis.published)} off={data.kpis.published == null} />
              <Figure label="Spent this month" value={spendText(data.kpis.spend)} off={data.kpis.spend == null} />
            </dl>

            <section aria-labelledby="autopilot" className="mt-12">
              <SectionTitle
                id="autopilot"
                aside={
                  <div className="flex items-center gap-3">
                    <Link to="/brands" className="inline-flex items-center gap-1 text-xs font-medium text-muted-foreground hover:text-foreground">
                      Brand settings <ArrowRight className="size-3.5" aria-hidden="true" />
                    </Link>
                    {data.brands?.length ? <MakePostsNow brands={data.brands} onDone={reload} /> : null}
                  </div>
                }
              >
                Autopilot
              </SectionTitle>
              {data.brands == null ? (
                <ErrorState message="Brand settings are not connected right now." onRetry={reload} />
              ) : data.brands.length === 0 ? (
                <EmptyState icon={Bot} title="No brands yet" action={<Button asChild><Link to="/brands">Add a brand</Link></Button>}>
                  Add a brand, then let autopilot draft posts for you to approve.
                </EmptyState>
              ) : (
                <Card className="gap-0 py-0">
                  <ul className="divide-y">
                    {data.brands.map((b) => (
                      <BrandRow key={b.id} brand={b} lastRunFailed={data.errors.includes('last_run')} />
                    ))}
                  </ul>
                </Card>
              )}
            </section>

            <section aria-labelledby="activity" className="mt-12">
              <SectionTitle
                id="activity"
                aside={
                  <Link to="/pipeline" className="inline-flex items-center gap-1 text-xs font-medium text-muted-foreground hover:text-foreground">
                    All posts <ArrowRight className="size-3.5" aria-hidden="true" />
                  </Link>
                }
              >
                Recent activity
              </SectionTitle>
              <ActivityList items={data.activity} failed={data.errors.includes('activity')} onRetry={reload} />
            </section>
          </div>
        ) : null}
      </Page>
    </>
  )
}
