import { useEffect, useMemo, useState } from 'react'
import { ImageIcon, ImageOff, X } from 'lucide-react'
import { api } from '@/lib/api'
import type { AssetRow } from '@/lib/types'
import { cn } from '@/lib/utils'
import { Button } from '@/components/ui/button'
import { Dialog, DialogContent, DialogDescription, DialogHeader, DialogTitle } from '@/components/ui/dialog'
import { Skeleton } from '@/components/ui/skeleton'

const IMAGE = /\.(png|jpe?g|webp|gif)$/i

let cache: Promise<AssetRow[]> | null = null
function loadImages(): Promise<AssetRow[]> {
  if (!cache) {
    cache = Promise.all([api.assets('approved'), api.assets('pending')])
      .then(([a, p]) => [...a, ...p].filter((x) => IMAGE.test(x.file)).sort((x, y) => y.id - x.id))
      .catch((e) => {
        cache = null
        throw e
      })
  }
  return cache
}

/** Pick an image asset by thumbnail instead of typing its number. */
export function AssetPicker({
  id,
  value,
  onChange,
  brand,
  label,
  emptyLabel = 'None',
  describedBy,
  invalid,
}: {
  id: string
  value: number | null
  onChange: (v: number | null) => void
  brand?: string
  label: string
  emptyLabel?: string
  describedBy?: string
  invalid?: boolean
}) {
  const [open, setOpen] = useState(false)
  const [rows, setRows] = useState<AssetRow[] | null>(null)
  const [failed, setFailed] = useState(false)
  const [onlyBrand, setOnlyBrand] = useState(true)

  useEffect(() => {
    let alive = true
    loadImages()
      .then((r) => alive && setRows(r))
      .catch(() => alive && setFailed(true))
    return () => {
      alive = false
    }
  }, [])

  const selected = rows?.find((r) => r.id === value)
  const shown = useMemo(
    () => (rows ?? []).filter((r) => !brand || !onlyBrand || r.brand === brand),
    [rows, brand, onlyBrand],
  )

  return (
    <div className="flex items-center gap-3">
      <button
        id={id}
        type="button"
        onClick={() => setOpen(true)}
        aria-describedby={describedBy}
        aria-invalid={invalid || undefined}
        className={cn(
          'flex h-14 min-w-0 flex-1 items-center gap-3 rounded-md border border-input bg-transparent px-2 text-left shadow-xs outline-none hover:bg-accent focus-visible:ring-[3px] focus-visible:ring-ring/50 dark:bg-input/30',
          invalid && 'border-destructive',
        )}
      >
        <span className="grid size-10 shrink-0 place-items-center overflow-hidden rounded bg-muted">
          {selected ? <img src={selected.url} alt="" className="size-full object-cover" /> : <ImageIcon className="size-4 text-muted-foreground" aria-hidden="true" />}
        </span>
        <span className="min-w-0">
          <span className="block truncate font-medium">{value ? `Image #${value}` : emptyLabel}</span>
          <span className="block truncate text-xs text-muted-foreground">{selected ? selected.brand : value ? 'Not in the list' : 'Choose from your assets'}</span>
        </span>
      </button>
      {value != null && (
        <Button type="button" variant="ghost" size="icon" onClick={() => onChange(null)} aria-label={`Clear ${label}`}>
          <X />
        </Button>
      )}
      <Dialog open={open} onOpenChange={setOpen}>
        <DialogContent className="max-w-2xl sm:max-w-2xl">
          <DialogHeader>
            <DialogTitle>{label}</DialogTitle>
            <DialogDescription>Approved and waiting images. Pick one.</DialogDescription>
          </DialogHeader>
          {brand && (
            <label className="flex items-center gap-2 text-sm">
              <input type="checkbox" checked={onlyBrand} onChange={(e) => setOnlyBrand(e.target.checked)} className="size-4 accent-[var(--primary)]" />
              Only {brand}
            </label>
          )}
          <div className="max-h-[60dvh] overflow-y-auto">
            {failed ? (
              <p className="py-8 text-center text-muted-foreground">Could not load images.</p>
            ) : !rows ? (
              <div className="grid grid-cols-3 gap-2 sm:grid-cols-4">
                {Array.from({ length: 8 }, (_, i) => <Skeleton key={i} className="aspect-square" />)}
              </div>
            ) : shown.length === 0 ? (
              <p className="flex flex-col items-center gap-2 py-10 text-center text-muted-foreground">
                <ImageOff className="size-5" aria-hidden="true" /> No images yet.
              </p>
            ) : (
              <ul className="grid grid-cols-3 gap-2 sm:grid-cols-4">
                {shown.map((r) => (
                  <li key={r.id}>
                    <button
                      type="button"
                      onClick={() => {
                        onChange(r.id)
                        setOpen(false)
                      }}
                      aria-pressed={r.id === value}
                      className={cn(
                        'group relative block aspect-square w-full overflow-hidden rounded-md bg-muted ring-1 ring-border outline-none focus-visible:ring-2 focus-visible:ring-ring',
                        r.id === value && 'ring-2 ring-primary',
                      )}
                    >
                      <img src={r.url} alt={`Image #${r.id}, ${r.brand}`} loading="lazy" className="size-full object-cover" />
                      <span className="absolute inset-x-0 bottom-0 bg-gradient-to-t from-black/70 to-transparent px-2 pt-4 pb-1 text-left text-[11px] font-medium text-white">
                        #{r.id} · {r.status === 'pending' ? 'waiting' : 'approved'}
                      </span>
                    </button>
                  </li>
                ))}
              </ul>
            )}
          </div>
        </DialogContent>
      </Dialog>
    </div>
  )
}
