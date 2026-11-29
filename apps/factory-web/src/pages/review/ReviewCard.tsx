import { forwardRef, useState, type CSSProperties } from 'react'
import { Check, Expand, X } from 'lucide-react'
import { accentSegments, timeAgo } from '@/lib/format'
import type { ReviewItem } from '@/lib/types'
import { cn } from '@/lib/utils'
import { BrandBadge, NetworkBadge } from '@/components/common'
import { Button } from '@/components/ui/button'
import { Card } from '@/components/ui/card'
import { Dialog, DialogContent, DialogDescription, DialogHeader, DialogTitle } from '@/components/ui/dialog'
import { Input } from '@/components/ui/input'
import { Label } from '@/components/ui/label'
import { Popover, PopoverContent, PopoverTrigger } from '@/components/ui/popover'
import { Spinner } from '@/components/ui/spinner'
import { aspect } from './logic'

export function Headline({ text }: { text: string }) {
  return (
    <>
      {accentSegments(text).map((s, i) =>
        s.accent ? (
          <mark key={i} className="rounded-sm bg-brand-soft px-0.5 text-inherit">
            {s.text}
          </mark>
        ) : (
          <span key={i}>{s.text}</span>
        ),
      )}
    </>
  )
}

function reducedMotion(): boolean {
  return typeof window !== 'undefined' && !!window.matchMedia?.('(prefers-reduced-motion: reduce)').matches
}

const KIND_LABEL: Record<ReviewItem['kind'], string> = { content: 'Post', asset: 'Image', draft: 'Text' }

function MediaFrame({ item, onOpen }: { item: ReviewItem; onOpen: () => void }) {
  const m = item.media!
  const r = aspect(item)
  const style = (r ? { aspectRatio: String(r), '--r': String(r) } : undefined) as CSSProperties | undefined
  return (
    <button
      type="button"
      onClick={onOpen}
      className={cn(
        'group/media relative mx-auto block overflow-hidden rounded-lg bg-muted ring-1 ring-border outline-none focus-visible:ring-2 focus-visible:ring-ring',
        r && 'w-[min(100%,calc(56vh*var(--r)))] sm:w-[min(100%,calc(400px*var(--r)))]',
        !r && 'w-full',
      )}
      style={style}
      aria-label={`Open a large preview of ${item.title || KIND_LABEL[item.kind]}`}
    >
      {m.kind === 'video' ? (
        <video src={m.url} muted playsInline preload="metadata" className="size-full object-cover" />
      ) : (
        <img
          src={m.url}
          alt=""
          loading="lazy"
          decoding="async"
          className={cn(r ? 'size-full object-cover' : 'h-auto max-h-[400px] w-full object-contain')}
        />
      )}
      <span className="absolute right-2 bottom-2 grid size-8 place-items-center rounded-md bg-black/70 text-white opacity-0 transition-opacity group-hover/media:opacity-100 group-focus-visible/media:opacity-100">
        <Expand className="size-4" aria-hidden="true" />
      </span>
    </button>
  )
}

export interface ReviewCardProps {
  item: ReviewItem
  active: boolean
  accent?: string | null
  rejectOpen: boolean
  /** A decision is in flight: the card stays in the queue, locked, until the server answers. */
  pending?: 'approve' | 'reject'
  onRejectOpenChange: (open: boolean) => void
  onActivate: () => void
  onApprove: () => void
  onReject: (note: string) => void
}

export const ReviewCard = forwardRef<HTMLElement, ReviewCardProps>(function ReviewCard(
  { item, active, accent, rejectOpen, pending, onRejectOpenChange, onActivate, onApprove, onReject },
  ref,
) {
  const [preview, setPreview] = useState(false)
  const [note, setNote] = useState('')
  const titleId = `rv-${item.key.replace(/[^a-z0-9]/gi, '-')}`
  const label = item.title || KIND_LABEL[item.kind]

  return (
    <article
      ref={ref}
      aria-labelledby={titleId}
      aria-current={active ? 'true' : undefined}
      aria-busy={pending ? 'true' : undefined}
      tabIndex={-1}
      onFocusCapture={onActivate}
      onPointerDown={onActivate}
      className="scroll-mt-24 rounded-xl outline-none focus-visible:ring-2 focus-visible:ring-ring"
      data-active={active || undefined}
    >
      <Card
        className={cn(
          'gap-0 overflow-hidden py-0 transition-[box-shadow,border-color]',
          active ? 'border-foreground/40' : 'hover:border-foreground/20',
          pending && 'opacity-70',
        )}
      >
        <div className={cn('grid gap-5 p-4 sm:p-5', item.media && 'md:grid-cols-[minmax(0,400px)_minmax(0,1fr)]')}>
          {item.media && <MediaFrame item={item} onOpen={() => setPreview(true)} />}
          <div className="flex min-w-0 flex-col">
            <div className="flex flex-wrap items-center gap-x-2 gap-y-1 text-xs text-muted-foreground">
              <BrandBadge name={item.brand} accent={accent} className="text-foreground" />
              {item.network && <span aria-hidden="true">·</span>}
              <NetworkBadge network={item.network} />
              {!item.media && (
                <>
                  <span aria-hidden="true">·</span>
                  <span>Text only</span>
                </>
              )}
              {item.autopilot && (
                <>
                  <span aria-hidden="true">·</span>
                  <span>{item.practice ? 'Practice draft' : 'Auto-drafted'}</span>
                </>
              )}
              {item.quality && (
                <>
                  <span aria-hidden="true">·</span>
                  <span className={cn('font-medium', item.quality.score < 7 ? 'text-destructive' : 'text-foreground')}>
                    Quality {item.quality.score}/10{item.quality.score < 7 ? ' · needs work' : ''}
                  </span>
                </>
              )}
              <time className="ml-auto" dateTime={item.created_at ?? undefined}>
                {timeAgo(item.created_at)}
              </time>
            </div>
            <h2 id={titleId} className="mt-3 text-base leading-snug font-semibold tracking-tight text-balance sm:text-lg">
              <Headline text={label} />
            </h2>
            {item.text && (
              <p className="mt-2 line-clamp-[8] text-sm leading-relaxed whitespace-pre-line text-muted-foreground">
                {item.text}
              </p>
            )}
            {item.quality?.design?.length ? (
              <p className="mt-2 text-xs text-destructive">
                Design check: {item.quality.design.map((x) => x.replace(/_/g, ' ')).join(', ')}
              </p>
            ) : null}
            {item.quality?.fix && (
              <p className={cn('mt-2 text-xs', item.quality.score < 7 ? 'text-destructive' : 'text-muted-foreground')}>
                Suggested fix: {item.quality.fix}
              </p>
            )}
            <div className="mt-auto flex flex-wrap items-center gap-2 pt-5">
              <Button onClick={onApprove} disabled={!!pending} className="min-w-28" aria-keyshortcuts={item.practice ? undefined : 'a'}>
                {pending === 'approve' ? <Spinner role={undefined} aria-hidden="true" /> : item.practice ? null : <Check />}
                {item.practice ? '👍 Thumbs up' : pending === 'approve' ? 'Approving…' : 'Approve'}
              </Button>
              <Popover
                open={rejectOpen}
                onOpenChange={(o) => {
                  onRejectOpenChange(o)
                  if (!o) setNote('')
                }}
              >
                <PopoverTrigger asChild>
                  <Button
                    variant="outline"
                    disabled={!!pending}
                    aria-keyshortcuts="r"
                    className="border-destructive/40 text-destructive hover:bg-destructive/10 hover:text-destructive dark:border-destructive/50"
                  >
                    {pending === 'reject' ? <Spinner role={undefined} aria-hidden="true" /> : item.practice ? null : <X />}
                    {item.practice ? '👎 Thumbs down' : pending === 'reject' ? 'Rejecting…' : 'Reject'}
                  </Button>
                </PopoverTrigger>
                <PopoverContent align="start" className="w-80">
                  <form
                    onSubmit={(e) => {
                      e.preventDefault()
                      if (item.practice && !note.trim()) return
                      onReject(note.trim())
                      setNote('')
                    }}
                    className="grid gap-3"
                  >
                    <div className="grid gap-1.5">
                      <Label htmlFor={`${titleId}-note`}>{item.practice ? 'Why not?' : 'Why not? (optional)'}</Label>
                      <Input
                        id={`${titleId}-note`}
                        value={note}
                        maxLength={500}
                        onChange={(e) => setNote(e.target.value)}
                        placeholder="Off brand, wrong tone…"
                        autoFocus
                      />
                      <p className="text-xs text-muted-foreground">{item.practice ? 'Your reason is saved as an Avoid lesson.' : 'Rejected posts never go out.'}</p>
                    </div>
                    <div className="flex justify-end gap-2">
                      <Button type="button" variant="ghost" onClick={() => onRejectOpenChange(false)}>
                        Cancel
                      </Button>
                      <Button type="submit" variant="destructive" disabled={item.practice && !note.trim()}>
                        {item.practice ? 'Save feedback' : 'Reject'}
                      </Button>
                    </div>
                  </form>
                </PopoverContent>
              </Popover>
            </div>
          </div>
        </div>
      </Card>

      {item.media && (
        <Dialog open={preview} onOpenChange={setPreview}>
          <DialogContent className="max-h-[95dvh] w-auto max-w-[min(95vw,1100px)] gap-3 p-3 sm:max-w-[min(95vw,1100px)]">
            <DialogHeader className="px-1 pt-1">
              <DialogTitle className="pr-8 text-sm">
                <Headline text={label} />
              </DialogTitle>
              <DialogDescription className="text-xs">
                {[item.brand, item.media.width && item.media.height ? `${item.media.width} × ${item.media.height}` : null]
                  .filter(Boolean)
                  .join(' · ')}
              </DialogDescription>
            </DialogHeader>
            {item.media.kind === 'video' ? (
              <video src={item.media.url} controls autoPlay={!reducedMotion()} muted playsInline className="max-h-[80dvh] w-auto rounded-md" />
            ) : (
              <img src={item.media.url} alt={`Large preview: ${label}`} className="mx-auto max-h-[80dvh] w-auto rounded-md object-contain" />
            )}
          </DialogContent>
        </Dialog>
      )}
    </article>
  )
})
