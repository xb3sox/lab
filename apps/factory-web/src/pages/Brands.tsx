import { useState } from 'react'
import { Pencil, Plus, Tags } from 'lucide-react'
import { api } from '@/lib/api'
import { useResource, useTitle } from '@/lib/hooks'
import { networkLabel } from '@/lib/format'
import type { Brand } from '@/lib/types'
import { cn } from '@/lib/utils'
import { Page, TopBar } from '@/components/layout/AppShell'
import { EmptyState, ErrorState } from '@/components/common'
import { Button } from '@/components/ui/button'
import { Card } from '@/components/ui/card'
import { Skeleton } from '@/components/ui/skeleton'
import { BrandEditor } from './brands/BrandEditor'

function autopilotLabel(b: Brand): { text: string; cls: string } {
  if (!b.plan?.autopilot) return { text: 'Autopilot off', cls: 'bg-secondary text-muted-foreground' }
  if (b.plan.dry_run ?? true) return { text: 'Dry run', cls: 'bg-amber-100 text-amber-900 dark:bg-amber-400/15 dark:text-amber-200' }
  return { text: 'Autopilot on', cls: 'bg-primary text-primary-foreground' }
}

function BrandCard({ brand, onEdit }: { brand: Brand; onEdit: () => void }) {
  const a = autopilotLabel(brand)
  const accent = brand.kit?.accent || null
  const nets = brand.plan?.networks ?? []
  return (
    <Card className="group gap-0 overflow-hidden py-0 shadow-none transition-colors hover:border-foreground/20">
      <div className="h-1.5" style={{ background: accent ?? 'var(--muted)' }} aria-hidden="true" />
      <div className="flex flex-1 flex-col gap-4 p-5">
        <div className="flex items-start gap-3">
          <span
            className="grid size-10 shrink-0 place-items-center rounded-lg text-sm font-bold text-[#18200a] ring-1 ring-black/10"
            style={{ background: accent ?? 'var(--brand)' }}
            aria-hidden="true"
          >
            {brand.name.slice(0, 1).toUpperCase()}
          </span>
          <div className="min-w-0 flex-1">
            <h2 className="truncate text-[15px] font-semibold tracking-tight">{brand.name}</h2>
            <p className="truncate text-[13px] text-muted-foreground">{brand.tone || 'No voice set'}</p>
          </div>
          <span className={cn('shrink-0 rounded-full px-2.5 py-0.5 text-xs font-semibold', a.cls)}>{a.text}</span>
        </div>
        <dl className="grid grid-cols-3 gap-3 text-[13px]">
          <div>
            <dt className="text-xs text-muted-foreground">Posts/day</dt>
            <dd className="font-medium tabular-nums">{brand.plan?.per_day ?? 0}</dd>
          </div>
          <div>
            <dt className="text-xs text-muted-foreground">Topics</dt>
            <dd className="font-medium tabular-nums">{brand.plan?.pillars?.length ?? 0}</dd>
          </div>
          <div>
            <dt className="text-xs text-muted-foreground">Colour</dt>
            <dd className="font-mono text-xs leading-5">{accent ?? '—'}</dd>
          </div>
        </dl>
        <div className="flex flex-wrap gap-1.5">
          {nets.length ? (
            nets.map((n) => (
              <span key={n} className="rounded-full bg-secondary px-2 py-0.5 text-xs font-medium text-secondary-foreground">
                {networkLabel(n)}
              </span>
            ))
          ) : (
            <span className="text-xs text-muted-foreground">No channels yet</span>
          )}
        </div>
        <div className="mt-auto border-t pt-4">
          <Button variant="outline" size="sm" onClick={onEdit} className="w-full sm:w-auto">
            <Pencil /> Edit {brand.name}
          </Button>
        </div>
      </div>
    </Card>
  )
}

export default function BrandsPage() {
  useTitle('Brands')
  const { data, error, loading, reload } = useResource(api.brands)
  const [editing, setEditing] = useState<Brand | null>(null)
  const [open, setOpen] = useState(false)
  const [session, setSession] = useState(0)

  const openEditor = (b: Brand | null) => {
    setEditing(b)
    setSession((n) => n + 1)
    setOpen(true)
  }
  const openNew = () => openEditor(null)

  return (
    <>
      <TopBar
        title="Brands"
        subtitle="Set each brand once. Designs and autopilot use it everywhere."
        actions={
          <Button onClick={openNew}>
            <Plus /> <span>Add brand</span>
          </Button>
        }
      />
      <Page>
        {error && !data ? (
          <ErrorState message={error.message} onRetry={reload} />
        ) : loading && !data ? (
          <div className="grid gap-4 md:grid-cols-2 xl:grid-cols-3" aria-busy="true" aria-label="Loading">
            {Array.from({ length: 3 }, (_, i) => <Skeleton key={i} className="h-60 rounded-xl" />)}
          </div>
        ) : data && data.length === 0 ? (
          <EmptyState icon={Tags} title="No brands yet" action={<Button onClick={openNew}><Plus /> Add your first brand</Button>}>
            A brand holds its colours, voice, topics and where it posts.
          </EmptyState>
        ) : (
          <div className="grid gap-4 md:grid-cols-2 xl:grid-cols-3">
            {(data ?? []).map((b) => (
              <BrandCard
                key={b.id}
                brand={b}
                onEdit={() => openEditor(b)}
              />
            ))}
          </div>
        )}
      </Page>
      <BrandEditor key={session} open={open} onOpenChange={setOpen} brand={editing} existingNames={(data ?? []).map((b) => b.name)} onSaved={reload} />
    </>
  )
}
