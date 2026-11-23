import { useState } from 'react'
import { Link } from 'react-router'
import { toast } from 'sonner'
import {
  ArrowRight, Bot, CalendarClock, CheckCircle2, CircleDashed, Inbox, Layers, Loader2, Play, Send, Sparkles,
  Wallet, XCircle,
} from 'lucide-react'
import { api } from '@/lib/api'
import { useResource, useTitle } from '@/lib/hooks'
import { greeting, money, networkLabel, timeAgo } from '@/lib/format'
import type { Activity, AutopilotReport, AutopilotState, HomeBrand, HomeData } from '@/lib/types'
import { cn } from '@/lib/utils'
import { Page, TopBar, useReviewCount } from '@/components/layout/AppShell'
import { BrandBadge, DataAlert, EmptyState, ErrorState, SectionTitle, errorList } from '@/components/common'
import { Button } from '@/components/ui/button'
import { Card } from '@/components/ui/card'
import { Skeleton } from '@/components/ui/skeleton'
import {
  AlertDialog, AlertDialogAction, AlertDialogCancel, AlertDialogContent, AlertDialogDescription,
  AlertDialogFooter, AlertDialogHeader, AlertDialogTitle, AlertDialogTrigger,
} from '@/components/ui/alert-dialog'

const STATE: Record<AutopilotState, { label: string; cls: string; hint: string }> = {
  on: {
    label: 'On',
    cls: 'bg-primary text-primary-foreground',
    hint: 'Makes posts on its own. Each one waits for you in Review.',
  },
  dry_run: {
    label: 'Dry run',
    cls: 'bg-amber-100 text-amber-900 dark:bg-amber-400/15 dark:text-amber-200',
    hint: 'Practice mode: makes ideas only. Nothing can be approved or posted.',
  },
  off: { label: 'Off', cls: 'bg-secondary text-muted-foreground', hint: 'Not making posts. Turn it on in Brands.' },
}

const OUTCOME: Record<string, string> = { made: 'Made a post', skipped: 'Skipped', failed: 'Something went wrong' }

function Kpi({
  label, value, note, icon: Icon, off, highlight, to,
}: {
  label: string
  value: string
  note: string
  icon: typeof Inbox
  off?: boolean
  highlight?: boolean
  to?: string
}) {
  const body = (
    <Card
      className={cn(
        'h-full gap-3 px-4 py-4 shadow-none transition-colors',
        highlight && 'border-primary/40 bg-brand-soft/40',
        to && 'hover:border-foreground/20',
      )}
    >
      <div className="flex items-center justify-between text-muted-foreground">
        <span className="text-xs font-medium">{label}</span>
        <Icon className="size-4" aria-hidden="true" />
      </div>
      <div>
        <p className={cn('text-2xl font-semibold tracking-tight tabular-nums', off && 'text-muted-foreground')}>{value}</p>
        <p className="mt-0.5 text-xs text-muted-foreground">{off ? 'not connected' : note}</p>
      </div>
    </Card>
  )
  return to ? (
    <Link to={to} className="block rounded-xl">
      {body}
    </Link>
  ) : (
    body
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

function RunNow({ brand, onDone }: { brand: HomeBrand; onDone: () => void }) {
  const [busy, setBusy] = useState(false)
  const disabled = brand.state === 'off'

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

  if (disabled) {
    return (
      <Button variant="outline" size="sm" asChild>
        <Link to="/brands">Turn on</Link>
      </Button>
    )
  }
  return (
    <AlertDialog>
      <AlertDialogTrigger asChild>
        <Button variant="outline" size="sm" disabled={busy}>
          {busy ? <Loader2 className="animate-spin" /> : <Play />}
          Run now
        </Button>
      </AlertDialogTrigger>
      <AlertDialogContent>
        <AlertDialogHeader>
          <AlertDialogTitle>Run autopilot now?</AlertDialogTitle>
          <AlertDialogDescription>
            This runs autopilot once for every brand that has it on, not only {brand.name}. Each brand still keeps its
            daily limit. New posts wait for you in Review; nothing goes out on its own. It can take a few minutes.
          </AlertDialogDescription>
        </AlertDialogHeader>
        <AlertDialogFooter>
          <AlertDialogCancel>Cancel</AlertDialogCancel>
          <AlertDialogAction onClick={run}>Run now</AlertDialogAction>
        </AlertDialogFooter>
      </AlertDialogContent>
    </AlertDialog>
  )
}

function BrandCard({ brand, onRan, lastRunFailed }: { brand: HomeBrand; onRan: () => void; lastRunFailed: boolean }) {
  const s = STATE[brand.state]
  const last = brand.last_run
  return (
    <Card className="gap-4 px-5 py-5 shadow-none">
      <div className="flex items-start justify-between gap-3">
        <div className="min-w-0">
          <BrandBadge name={brand.name} accent={brand.accent} className="border-transparent bg-transparent px-0 text-sm font-semibold" />
          <p className="mt-1 text-xs text-muted-foreground">{s.hint}</p>
        </div>
        <span className={cn('shrink-0 rounded-full px-2.5 py-0.5 text-xs font-semibold', s.cls)}>{s.label}</span>
      </div>
      <dl className="grid grid-cols-2 gap-3 text-sm">
        <div>
          <dt className="text-xs text-muted-foreground">Posts per day</dt>
          <dd className="font-medium tabular-nums">{brand.per_day}</dd>
        </div>
        <div>
          <dt className="text-xs text-muted-foreground">Waiting for you</dt>
          <dd className="font-medium tabular-nums">
            {brand.waiting ? (
              <Link to="/review" className="underline-offset-4 hover:underline">
                {brand.waiting}
              </Link>
            ) : (
              0
            )}
          </dd>
        </div>
      </dl>
      <div className="flex items-end justify-between gap-3 border-t pt-4">
        <p className="min-w-0 text-xs text-muted-foreground">
          {last ? (
            <>
              <span className="font-medium text-foreground">{OUTCOME[last.outcome] ?? last.outcome}</span>
              {' · '}
              {timeAgo(last.at)}
              {last.detail && <span className="mt-0.5 block truncate" title={last.detail}>{last.detail}</span>}
            </>
          ) : lastRunFailed ? (
            'Last run could not load'
          ) : (
            'No run yet'
          )}
        </p>
        <RunNow brand={brand} onDone={onRan} />
      </div>
    </Card>
  )
}

function activityLine(a: Activity): { icon: typeof Inbox; tone: string; text: string } {
  const title = a.title ? `“${a.title}”` : 'a post'
  if (a.type === 'approval') {
    return a.outcome === 'approved'
      ? { icon: CheckCircle2, tone: 'text-success', text: `You approved ${title}` }
      : { icon: XCircle, tone: 'text-muted-foreground', text: `You rejected ${title}` }
  }
  if (a.type === 'publication') {
    const where = a.detail ? ` on ${networkLabel(a.detail)}` : ''
    if (a.outcome === 'confirmed') return { icon: Send, tone: 'text-success', text: `Posted ${title}${where}` }
    if (a.outcome === 'failed') return { icon: XCircle, tone: 'text-destructive', text: `Could not post ${title}${where}` }
    return { icon: CalendarClock, tone: 'text-foreground', text: `Scheduled ${title}${where}` }
  }
  if (a.outcome === 'made') return { icon: Sparkles, tone: 'text-brand-ink', text: `Autopilot made a post${a.brand ? ` for ${a.brand}` : ''}` }
  if (a.outcome === 'failed') return { icon: XCircle, tone: 'text-destructive', text: `Autopilot hit a problem${a.brand ? ` for ${a.brand}` : ''}` }
  return { icon: CircleDashed, tone: 'text-muted-foreground', text: `Autopilot skipped${a.brand ? ` ${a.brand}` : ''}` }
}

function ActivityList({ items, failed, onRetry }: { items: Activity[]; failed: boolean; onRetry: () => void }) {
  if (!items.length && failed) {
    return <ErrorState message="Recent activity could not load." onRetry={onRetry} />
  }
  if (!items.length) {
    return <p className="rounded-xl border border-dashed px-4 py-8 text-center text-muted-foreground">Nothing has happened yet today.</p>
  }
  return (
    <Card className="gap-0 py-1 shadow-none">
      <ol>
        {items.map((a, i) => {
          const { icon: Icon, tone, text } = activityLine(a)
          return (
            <li key={i} className="flex items-start gap-3 border-b px-4 py-3 last:border-b-0">
              <Icon className={cn('mt-0.5 size-4 shrink-0', tone)} aria-hidden="true" />
              <div className="min-w-0 flex-1">
                <p className="truncate">{text}</p>
                {a.type === 'autopilot' && a.detail && <p className="truncate text-xs text-muted-foreground">{a.detail}</p>}
              </div>
              <time className="shrink-0 text-xs text-muted-foreground tabular-nums" dateTime={a.at ?? undefined}>
                {timeAgo(a.at)}
              </time>
            </li>
          )
        })}
      </ol>
    </Card>
  )
}

function HomeSkeleton() {
  return (
    <div aria-busy="true" aria-label="Loading">
      <Skeleton className="h-8 w-64" />
      <Skeleton className="mt-2 h-4 w-80" />
      <div className="mt-8 grid grid-cols-2 gap-3 lg:grid-cols-5">
        {Array.from({ length: 5 }, (_, i) => (
          <Skeleton key={i} className="h-[104px] rounded-xl" />
        ))}
      </div>
      <div className="mt-10 grid gap-3 md:grid-cols-2 xl:grid-cols-3">
        {Array.from({ length: 3 }, (_, i) => (
          <Skeleton key={i} className="h-52 rounded-xl" />
        ))}
      </div>
    </div>
  )
}

export default function HomePage() {
  useTitle('Home')
  const { data, error, loading, reload } = useResource(api.home)
  const { count } = useReviewCount()
  const waiting = count ?? data?.kpis.waiting ?? null

  return (
    <>
      <TopBar
        title="Home"
        actions={
          <Button asChild>
            <Link to="/review">
              <Inbox /> Review{waiting ? ` (${waiting})` : ''}
            </Link>
          </Button>
        }
      />
      <Page>
        {error && !data ? (
          <ErrorState message={error.message} onRetry={reload} />
        ) : loading && !data ? (
          <HomeSkeleton />
        ) : data ? (
          <div className="animate-in fade-in duration-300">
            {data.errors.length ? (
              <DataAlert className="mb-6" onRetry={reload}>
                Could not load {errorList(data.errors)}. What you see may be incomplete.
              </DataAlert>
            ) : null}
            <section aria-labelledby="hello">
              <h2 id="hello" className="text-2xl font-semibold tracking-tight sm:text-[28px]">
                {greeting()}.
              </h2>
              <p className="mt-1.5 text-[15px] text-muted-foreground">
                {waiting ? (
                  <>
                    <Link to="/review" className="font-medium text-foreground underline decoration-primary/60 decoration-2 underline-offset-4">
                      {waiting} {waiting === 1 ? 'post waits' : 'posts wait'} for you
                    </Link>
                    .{' '}
                  </>
                ) : (
                  'Nothing waits for you right now. '
                )}
                {data.kpis.scheduled ? `${data.kpis.scheduled} scheduled to go out.` : 'Nothing is scheduled yet.'}
              </p>
            </section>

            <section aria-label="Today in numbers" className="mt-7 grid grid-cols-2 gap-3 lg:grid-cols-5">
              <Kpi label="In pipeline" value={n(data.kpis.pipeline)} note="ideas to scheduled" icon={Layers} off={data.kpis.pipeline == null} to="/pipeline" />
              <Kpi label="Waiting for you" value={n(waiting)} note="ready to review" icon={Inbox} off={waiting == null} highlight={!!waiting} to="/review" />
              <Kpi label="Scheduled" value={n(data.kpis.scheduled)} note="queued to post" icon={CalendarClock} off={data.kpis.scheduled == null} />
              <Kpi label="Published" value={n(data.kpis.published)} note="already live" icon={Send} off={data.kpis.published == null} />
              <Kpi label="Spend this month" value={spendText(data.kpis.spend)} note="paid services" icon={Wallet} off={data.kpis.spend == null} />
            </section>

            <section aria-labelledby="autopilot" className="mt-10">
              <SectionTitle
                id="autopilot"
                aside={
                  <Link to="/brands" className="inline-flex items-center gap-1 text-xs font-medium text-muted-foreground hover:text-foreground">
                    Brand settings <ArrowRight className="size-3.5" aria-hidden="true" />
                  </Link>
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
                <div className="grid gap-3 md:grid-cols-2 xl:grid-cols-3">
                  {data.brands.map((b) => (
                    <BrandCard key={b.id} brand={b} onRan={reload} lastRunFailed={data.errors.includes('last_run')} />
                  ))}
                </div>
              )}
            </section>

            <section aria-labelledby="activity" className="mt-10">
              <SectionTitle id="activity">Recent activity</SectionTitle>
              <ActivityList items={data.activity} failed={data.errors.includes('activity')} onRetry={reload} />
            </section>
          </div>
        ) : null}
      </Page>
    </>
  )
}
