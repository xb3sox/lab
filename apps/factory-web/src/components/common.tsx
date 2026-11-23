import type { ComponentType, ReactNode } from 'react'
import { AlertCircle, RotateCw, TriangleAlert } from 'lucide-react'
import { cn } from '@/lib/utils'
import { networkLabel } from '@/lib/format'
import { Alert, AlertDescription, AlertTitle } from '@/components/ui/alert'
import { Button } from '@/components/ui/button'

export function EmptyState({
  icon: Icon,
  title,
  children,
  action,
  className,
}: {
  icon: ComponentType<{ className?: string }>
  title: string
  children?: ReactNode
  action?: ReactNode
  className?: string
}) {
  return (
    <div className={cn('flex flex-col items-center rounded-xl border border-dashed px-6 py-14 text-center', className)}>
      <div className="mb-4 grid size-12 place-items-center rounded-2xl bg-brand-soft text-brand-ink">
        <Icon className="size-6" aria-hidden="true" />
      </div>
      <h2 className="text-base font-semibold">{title}</h2>
      {children && <div className="mt-1.5 max-w-sm text-muted-foreground">{children}</div>}
      {action && <div className="mt-5">{action}</div>}
    </div>
  )
}

export function ErrorState({ message, onRetry }: { message: string; onRetry?: () => void }) {
  return (
    <div role="alert" className="flex flex-col items-start gap-3 rounded-xl border border-destructive/30 bg-destructive/5 p-4 sm:flex-row sm:items-center">
      <AlertCircle className="size-5 shrink-0 text-destructive" aria-hidden="true" />
      <p className="flex-1">{message}</p>
      {onRetry && (
        <Button variant="outline" size="sm" onClick={onRetry}>
          <RotateCw /> Try again
        </Button>
      )}
    </div>
  )
}

/** Some of a page's data failed to load: say so plainly (never show it as "nothing here") and offer Retry. */
export function DataAlert({
  title = 'Some data could not load',
  children,
  onRetry,
  className,
}: {
  title?: string
  children: ReactNode
  onRetry: () => void
  className?: string
}) {
  return (
    <Alert variant="destructive" className={className}>
      <TriangleAlert aria-hidden="true" />
      <AlertTitle>{title}</AlertTitle>
      <AlertDescription>
        <p>{children}</p>
        <Button variant="outline" size="sm" className="mt-2 text-foreground" onClick={onRetry}>
          <RotateCw /> Retry
        </Button>
      </AlertDescription>
    </Alert>
  )
}

const ERROR_LABEL: Record<string, string> = {
  posts: 'posts',
  images: 'images',
  texts: 'texts',
  media: 'previews',
  activity: 'recent activity',
  last_run: 'last run times',
}

/** "posts and images" from API error codes. */
export function errorList(codes: string[]): string {
  const names = codes.map((c) => ERROR_LABEL[c] ?? c)
  return names.length > 1 ? `${names.slice(0, -1).join(', ')} and ${names[names.length - 1]}` : names[0] ?? ''
}

/** A small coloured dot + name; the colour is the brand's kit accent when it has one. */
export function BrandBadge({ name, accent, className }: { name: string | null; accent?: string | null; className?: string }) {
  if (!name) return null
  return (
    <span className={cn('inline-flex max-w-full items-center gap-1.5 rounded-full border bg-background px-2 py-0.5 text-xs font-medium', className)}>
      <span
        aria-hidden="true"
        className="size-2 shrink-0 rounded-full bg-muted-foreground/50 ring-1 ring-black/10"
        style={accent ? { background: accent } : undefined}
      />
      <span className="truncate">{name}</span>
    </span>
  )
}

export function NetworkBadge({ network }: { network: string | null }) {
  if (!network) return null
  return (
    <span className="inline-flex items-center rounded-full bg-secondary px-2 py-0.5 text-xs font-medium text-secondary-foreground">
      {networkLabel(network)}
    </span>
  )
}

export function Kbd({ children }: { children: ReactNode }) {
  return (
    <kbd className="inline-flex h-5 min-w-5 items-center justify-center rounded border bg-muted px-1 text-[11px] font-medium text-muted-foreground shadow-[inset_0_-1px_0_var(--border)]">
      {children}
    </kbd>
  )
}

export function SectionTitle({ children, aside, id }: { children: ReactNode; aside?: ReactNode; id?: string }) {
  return (
    <div className="mb-3 flex items-end justify-between gap-4">
      <h2 id={id} className="text-[13px] font-semibold tracking-tight text-foreground">
        {children}
      </h2>
      {aside}
    </div>
  )
}
