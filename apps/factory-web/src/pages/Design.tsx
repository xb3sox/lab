import { useEffect, useMemo, useState } from 'react'
import { Link, useSearchParams } from 'react-router'
import { toast } from 'sonner'
import { ArrowRight, Loader2, Palette } from 'lucide-react'
import { ApiError, api } from '@/lib/api'
import { useResource, useTitle } from '@/lib/hooks'
import { accentSegments } from '@/lib/format'
import type { DesignIn, DesignOut } from '@/lib/types'
import { cn } from '@/lib/utils'
import { Page, TopBar } from '@/components/layout/AppShell'
import { EmptyState, ErrorState } from '@/components/common'
import { AssetPicker } from '@/components/AssetPicker'
import { Button } from '@/components/ui/button'
import { Card } from '@/components/ui/card'
import { Input } from '@/components/ui/input'
import { Label } from '@/components/ui/label'
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from '@/components/ui/select'
import { Skeleton } from '@/components/ui/skeleton'
import { Textarea } from '@/components/ui/textarea'
import { Spinner } from '@/components/ui/spinner'
import { Tabs, TabsContent, TabsList, TabsTrigger } from '@/components/ui/tabs'
import { PastDesigns } from './Assets'

const SIZES: { id: DesignIn['size']; label: string; ratio: string; w: number; h: number }[] = [
  { id: 'feed', label: 'Feed post', ratio: '4:5', w: 4, h: 5 },
  { id: 'story', label: 'Story / reel', ratio: '9:16', w: 9, h: 16 },
  { id: 'square', label: 'Square', ratio: '1:1', w: 1, h: 1 },
]

const LAST_KEY = 'fw-last-design'

function readLast(): DesignOut | null {
  try {
    const v = sessionStorage.getItem(LAST_KEY)
    return v ? (JSON.parse(v) as DesignOut) : null
  } catch {
    return null
  }
}

function Segmented<T extends string>({
  label, value, onChange, options,
}: {
  label: string
  value: T
  onChange: (v: T) => void
  options: { id: T; label: string; hint?: string }[]
}) {
  return (
    <fieldset className="grid gap-1.5">
      <legend className="mb-1.5 text-sm font-medium">{label}</legend>
      <div className="grid auto-cols-fr grid-flow-col gap-1 rounded-lg bg-muted p-1">
        {options.map((o) => (
          <label
            key={o.id}
            className={cn(
              'flex cursor-pointer flex-col items-center justify-center rounded-md px-2 py-1.5 text-center text-meta font-medium transition-colors has-[:focus-visible]:ring-2 has-[:focus-visible]:ring-ring',
              value === o.id ? 'bg-background text-foreground shadow-sm' : 'text-muted-foreground hover:text-foreground',
            )}
          >
            <input type="radio" className="sr-only" name={label} value={o.id} checked={value === o.id} onChange={() => onChange(o.id)} />
            {o.label}
            {o.hint && <span className="text-[11px] font-normal text-muted-foreground">{o.hint}</span>}
          </label>
        ))}
      </div>
    </fieldset>
  )
}

const usesPhoto = (t: DesignIn['template']) => t === 'photo' || t === 'split'

/** The real render (same HTML and checks as the saved design), refreshed 700 ms after typing stops. */
function RealPreview({ d, brand, accent }: { d: DesignIn; brand: string; accent: string }) {
  const [url, setUrl] = useState<string | null>(null)
  const [loading, setLoading] = useState(false)
  const [failed, setFailed] = useState(false)
  const s = SIZES.find((x) => x.id === d.size)!
  const ready = !!brand && !!d.headline.trim() && !(usesPhoto(d.template) && !d.photo_asset_id)
  const key = JSON.stringify({ ...d, brand })
  useEffect(() => {
    if (!ready) return
    const ctl = new AbortController()
    const t = window.setTimeout(async () => {
      setLoading(true)
      try {
        const next = await api.designPreview({ ...JSON.parse(key) }, ctl.signal)
        setFailed(false)
        setUrl((old) => {
          if (old) URL.revokeObjectURL(old)
          return next
        })
      } catch (e) {
        if ((e as Error).name !== 'AbortError') setFailed(true)
      } finally {
        if (!ctl.signal.aborted) setLoading(false)
      }
    }, 700)
    return () => {
      ctl.abort()
      window.clearTimeout(t)
    }
  }, [key, ready])
  if (!ready || failed || !url) {
    return (
      <div className="grid gap-2">
        <LivePreview d={d} accent={accent} />
        <p className="text-center text-xs text-muted-foreground" role="status">
          {failed ? 'Real preview unavailable; showing a rough sketch.' : !ready ? 'Add a headline to see the real design.' : 'Rendering…'}
        </p>
      </div>
    )
  }
  return (
    <div className="relative mx-auto w-fit">
      <img
        src={url}
        alt="Preview of the design as it will be saved"
        className={cn('mx-auto block w-auto rounded-lg shadow-lg ring-1 ring-border transition-opacity', loading && 'opacity-60')}
        style={{ maxHeight: 460, aspectRatio: `${s.w} / ${s.h}` }}
      />
      {loading && <Spinner className="absolute top-3 right-3 size-5 text-white" />}
    </div>
  )
}

function LivePreview({ d, accent }: { d: DesignIn; accent: string }) {
  const s = SIZES.find((x) => x.id === d.size)!
  return (
    <div
      className="relative mx-auto flex w-full flex-col justify-between overflow-hidden rounded-lg bg-[#0b0b0d] p-[6%] text-white shadow-lg ring-1 ring-border"
      style={{ aspectRatio: `${s.w} / ${s.h}`, maxWidth: `calc(440px * ${s.w / s.h})`, containerType: 'inline-size' }}
      aria-label="Rough preview"
      role="img"
    >
      {usesPhoto(d.template) && (
        <div className="absolute inset-0 bg-[radial-gradient(120%_80%_at_70%_20%,#3b3f47,#0b0b0d)]" aria-hidden="true" />
      )}
      <span className="relative w-fit rounded-full px-2 py-0.5 text-[10px] font-semibold text-black uppercase" style={{ background: accent }}>
        {d.template}
      </span>
      <div className="relative">
        <p className="text-[clamp(16px,8.5cqw,42px)] leading-[1.05] font-extrabold tracking-tight">
          {accentSegments(d.headline || 'Your *headline* here').map((x, i) => (
            <span key={i} style={x.accent ? { color: accent } : undefined}>
              {x.text}
            </span>
          ))}
        </p>
        {d.body && <p className="mt-3 line-clamp-3 text-[clamp(11px,3.4cqw,16px)] text-white/75">{d.body}</p>}
      </div>
      <div className="relative flex items-center justify-between text-[11px]">
        <span className="rounded-md px-2.5 py-1 font-semibold text-black" style={{ background: accent }}>
          {d.cta || 'Brand button'}
        </span>
      </div>
    </div>
  )
}

export default function DesignPage() {
  useTitle('Create')
  const [params, setParams] = useSearchParams()
  const view = params.get('view') === 'past' ? 'past' : 'new'
  const brands = useResource(api.brands)
  const [d, setD] = useState<DesignIn>({ brand: '', template: 'bold', size: 'feed', headline: '', body: '', cta: '', photo_asset_id: null })
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const [last, setLast] = useState<DesignOut | null>(readLast)

  // The first brand is the default until the owner picks one (derived, not copied into state).
  const brandName = d.brand || brands.data?.[0]?.name || ''
  const brand = useMemo(() => brands.data?.find((b) => b.name === brandName), [brands.data, brandName])
  const accent = brand?.kit?.accent || '#d9ff3f'
  const set = <K extends keyof DesignIn>(k: K, v: DesignIn[K]) => setD((p) => ({ ...p, [k]: v }))

  async function submit(e: React.FormEvent) {
    e.preventDefault()
    setError(null)
    if (!d.headline.trim()) {
      setError('Write a headline first.')
      return
    }
    if (usesPhoto(d.template) && !d.photo_asset_id) {
      setError('Pick a photo, or switch to Bold or Minimal.')
      return
    }
    setBusy(true)
    try {
      const out = await api.design({ ...d, brand: brandName, photo_asset_id: usesPhoto(d.template) ? d.photo_asset_id : null })
      setLast(out)
      try {
        sessionStorage.setItem(LAST_KEY, JSON.stringify(out))
      } catch {
        /* ignore */
      }
      toast.success('Design made.', { description: 'It is waiting for you in Review.' })
    } catch (x) {
      setError(x instanceof ApiError ? x.message : 'Could not make the design.')
    } finally {
      setBusy(false)
    }
  }

  return (
    <>
      <TopBar
        title="Create"
        subtitle="Make a design in your brand colours. It lands in Review, never straight on a channel."
        actions={
          <Button variant="outline" asChild>
            <Link to="/review">Open Review</Link>
          </Button>
        }
      />
      <Page>
        <Tabs
          value={view}
          onValueChange={(v) => setParams(v === 'past' ? { view: 'past' } : {}, { replace: true })}
          className="gap-5"
        >
          <TabsList aria-label="Create">
            <TabsTrigger value="new">New design</TabsTrigger>
            <TabsTrigger value="past">Past designs</TabsTrigger>
          </TabsList>
          <TabsContent value="past">
            <PastDesigns />
          </TabsContent>
          <TabsContent value="new">
        {brands.error && !brands.data ? (
          <ErrorState message={brands.error.message} onRetry={brands.reload} />
        ) : !brands.data ? (
          <div className="grid gap-6 lg:grid-cols-2">
            <Skeleton className="h-[520px] rounded-xl" />
            <Skeleton className="h-[520px] rounded-xl" />
          </div>
        ) : brands.data.length === 0 ? (
          <EmptyState icon={Palette} title="Add a brand first" action={<Button asChild><Link to="/brands">Go to Brands</Link></Button>}>
            Designs use a brand's colours, button and footer.
          </EmptyState>
        ) : (
          <div className="grid items-start gap-6 lg:grid-cols-[minmax(0,1fr)_minmax(0,1fr)]">
            <Card className="gap-0 py-0">
              <form onSubmit={submit} className="grid gap-5 p-5 sm:p-6" noValidate>
                <div className="grid gap-1.5">
                  <Label htmlFor="d-brand">Brand</Label>
                  <Select value={brandName} onValueChange={(v) => set('brand', v)}>
                    <SelectTrigger id="d-brand" className="w-full">
                      <SelectValue placeholder="Choose a brand" />
                    </SelectTrigger>
                    <SelectContent>
                      {brands.data.map((b) => (
                        <SelectItem key={b.id} value={b.name}>
                          {b.name}
                        </SelectItem>
                      ))}
                    </SelectContent>
                  </Select>
                </div>
                <Segmented
                  label="Style"
                  value={d.template}
                  onChange={(v) => set('template', v)}
                  options={[
                    { id: 'bold', label: 'Bold', hint: 'dark' },
                    { id: 'minimal', label: 'Minimal', hint: 'light' },
                    { id: 'photo', label: 'Photo', hint: 'text on image' },
                    { id: 'split', label: 'Split', hint: 'image on top' },
                  ]}
                />
                <div className="grid gap-5 sm:grid-cols-2">
                  <Segmented
                    label="Size"
                    value={d.size}
                    onChange={(v) => set('size', v)}
                    options={SIZES.map((s) => ({ id: s.id, label: s.label.split(' ')[0], hint: s.ratio }))}
                  />
                  <span />
                </div>
                <div className="grid gap-1.5">
                  <Label htmlFor="d-headline">Headline</Label>
                  <Input id="d-headline" value={d.headline} maxLength={120} onChange={(e) => set('headline', e.target.value)} placeholder="Create once. *Post* everywhere." aria-describedby="d-headline-help" />
                  <p id="d-headline-help" className="text-xs text-muted-foreground">
                    Wrap a word in *stars* to colour it with the brand accent. {d.headline.length}/120
                  </p>
                </div>
                <div className="grid gap-1.5">
                  <Label htmlFor="d-body">Supporting line <span className="font-normal text-muted-foreground">(optional)</span></Label>
                  <Textarea id="d-body" rows={2} value={d.body} maxLength={280} onChange={(e) => set('body', e.target.value)} />
                </div>
                <div className="grid gap-1.5">
                  <Label htmlFor="d-cta">Button text <span className="font-normal text-muted-foreground">(optional)</span></Label>
                  <Input id="d-cta" value={d.cta} maxLength={40} onChange={(e) => set('cta', e.target.value)} placeholder={brand?.kit?.cta || 'From the brand kit'} />
                </div>
                {usesPhoto(d.template) && (
                  <div className="grid gap-1.5">
                    <Label htmlFor="d-photo">Background photo</Label>
                    <AssetPicker id="d-photo" value={d.photo_asset_id} onChange={(v) => set('photo_asset_id', v)} label="Choose a background photo" brand={brandName} emptyLabel="No photo yet" />
                  </div>
                )}
                {error && (
                  <p role="alert" className="rounded-md bg-destructive/10 px-3 py-2 text-meta font-medium text-destructive">
                    {error}
                  </p>
                )}
                <div className="flex flex-wrap items-center gap-3 border-t pt-5">
                  <Button type="submit" disabled={busy} className="min-w-36">
                    {busy ? <Loader2 className="animate-spin" /> : <Palette />}
                    {busy ? 'Making…' : 'Make design'}
                  </Button>
                  <span className="text-xs text-muted-foreground">Takes about 3 seconds. Free, made on this machine.</span>
                </div>
              </form>
            </Card>

            <div className="grid gap-6 lg:sticky lg:top-20">
              <section aria-labelledby="pv">
                <h2 id="pv" className="mb-3 text-meta font-semibold">Preview</h2>
                <div className="rounded-xl border bg-muted/40 p-6">
                  <RealPreview d={d} brand={brandName} accent={accent} />
                </div>
              </section>
              <section aria-labelledby="lr">
                <h2 id="lr" className="mb-3 text-meta font-semibold">Your latest design</h2>
                {last ? (
                  <Card className="gap-3 p-4">
                    <img src={last.url} alt={`Design #${last.asset_id}`} className="mx-auto max-h-[420px] w-auto rounded-md ring-1 ring-border" />
                    <div className="flex items-center justify-between text-meta">
                      <span className="text-muted-foreground">
                        Image #{last.asset_id}
                        {last.seconds ? ` · ${last.seconds}s` : ''}
                      </span>
                      <Link to="/review" className="inline-flex items-center gap-1 font-medium text-brand-ink hover:underline">
                        Review it <ArrowRight className="size-3.5" aria-hidden="true" />
                      </Link>
                    </div>
                  </Card>
                ) : (
                  <p className="rounded-xl border border-dashed px-4 py-8 text-center text-muted-foreground">Your next design appears here.</p>
                )}
              </section>
            </div>
          </div>
        )}
          </TabsContent>
        </Tabs>
      </Page>
    </>
  )
}
