import type { ComponentType, ReactNode } from 'react'
import { AlertCircle, RotateCw, TriangleAlert } from 'lucide-react'
import { cn } from '@/lib/utils'
import { networkLabel } from '@/lib/format'
import { Alert, AlertDescription, AlertTitle } from '@/components/ui/alert'
import { Button } from '@/components/ui/button'
import { Empty, EmptyContent, EmptyDescription, EmptyHeader, EmptyMedia, EmptyTitle } from '@/components/ui/empty'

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
    <Empty className={cn('border', className)}>
      <EmptyHeader>
        <EmptyMedia variant="icon">
          <Icon className="size-5" aria-hidden="true" />
        </EmptyMedia>
        <EmptyTitle>
          <h2 className="text-base font-semibold">{title}</h2>
        </EmptyTitle>
        {children && <EmptyDescription>{children}</EmptyDescription>}
      </EmptyHeader>
      {action && <EmptyContent>{action}</EmptyContent>}
    </Empty>
  )
}

export function ErrorState({ message, onRetry }: { message: string; onRetry?: () => void }) {
  return (
    <Alert variant="destructive">
      <AlertCircle aria-hidden="true" />
      <AlertDescription>
        <p className="text-foreground">{message}</p>
        {onRetry && (
          <Button variant="outline" size="sm" className="mt-2 text-foreground" onClick={onRetry}>
            <RotateCw /> Try again
          </Button>
        )}
      </AlertDescription>
    </Alert>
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
    <span className={cn('inline-flex max-w-full items-center gap-1.5 text-xs font-medium', className)}>
      <span
        aria-hidden="true"
        className="size-2 shrink-0 rounded-full bg-muted-foreground/50 ring-1 ring-foreground/10"
        style={accent ? { background: accent } : undefined}
      />
      <span className="truncate">{name}</span>
    </span>
  )
}

export function NetworkBadge({ network }: { network: string | null }) {
  if (!network) return null
  return (
    <span className="inline-flex items-center text-xs text-muted-foreground">{networkLabel(network)}</span>
  )
}

export function SectionTitle({ children, aside, id }: { children: ReactNode; aside?: ReactNode; id?: string }) {
  return (
    <div className="mb-3 flex items-end justify-between gap-4">
      <h2 id={id} className="text-title font-semibold tracking-tight text-foreground">
        {children}
      </h2>
      {aside}
    </div>
  )
}
