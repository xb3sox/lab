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
  if (!b.plan?.autopilot) return { text: 'Autopilot off', cls: 'text-muted-foreground' }
  if (b.plan.dry_run ?? true) return { text: 'Practice mode', cls: 'text-warning' }
  return { text: 'Autopilot on', cls: 'text-brand-ink' }
}

/** One brand per row: swatch, name and voice, the plan in one line, and Edit. */
function BrandRow({ brand, onEdit }: { brand: Brand; onEdit: () => void }) {
  const a = autopilotLabel(brand)
  const accent = brand.kit?.accent || null
  const nets = brand.plan?.networks ?? []
  const perDay = brand.plan?.per_day ?? 0
  const topics = brand.plan?.pillars?.length ?? 0
  return (
    <li className="grid gap-x-6 gap-y-2 px-4 py-4 sm:px-5 md:grid-cols-[minmax(0,1.2fr)_minmax(0,1fr)_auto] md:items-center">
      <div className="flex min-w-0 items-start gap-3">
        <span
          className="mt-1 size-3.5 shrink-0 rounded-full ring-1 ring-foreground/15"
          style={{ background: accent ?? 'var(--muted)' }}
          title={accent ?? 'No brand colour'}
          aria-hidden="true"
        />
        <div className="min-w-0">
          <h2 className="truncate text-[15px] font-semibold tracking-tight">{brand.name}</h2>
          <p className="truncate text-[13px] text-muted-foreground">{brand.tone || 'No voice set'}</p>
        </div>
      </div>
      <p className="min-w-0 text-xs text-muted-foreground md:pl-0 pl-6.5">
        <span className={cn('font-medium', a.cls)}>{a.text}</span>
        {' · '}
        {perDay} a day · {topics} {topics === 1 ? 'topic' : 'topics'}
        <span className="block truncate">{nets.length ? nets.map(networkLabel).join(', ') : 'No channels yet'}</span>
      </p>
      <div className="pl-6.5 md:justify-self-end md:pl-0">
        <Button variant="outline" size="sm" onClick={onEdit} aria-label={`Edit ${brand.name}`}>
          <Pencil /> Edit
        </Button>
      </div>
    </li>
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
          <Skeleton className="h-56 w-full rounded-xl" aria-busy="true" aria-label="Loading" />
        ) : data && data.length === 0 ? (
          <EmptyState icon={Tags} title="No brands yet" action={<Button onClick={openNew}><Plus /> Add your first brand</Button>}>
            A brand holds its colours, voice, topics and where it posts.
          </EmptyState>
        ) : (
          <Card className="gap-0 py-0">
            <ul className="divide-y">
              {(data ?? []).map((b) => (
                <BrandRow key={b.id} brand={b} onEdit={() => openEditor(b)} />
              ))}
            </ul>
          </Card>
        )}
      </Page>
      <BrandEditor key={session} open={open} onOpenChange={setOpen} brand={editing} existingNames={(data ?? []).map((b) => b.name)} onSaved={reload} />
    </>
  )
}
