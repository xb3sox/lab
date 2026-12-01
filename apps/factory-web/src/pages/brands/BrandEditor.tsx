import { useId, useState } from 'react'
import { toast } from 'sonner'
import { Info } from 'lucide-react'
import { ApiError, api } from '@/lib/api'
import { accentSegments, networkLabel } from '@/lib/format'
import { useResource } from '@/lib/hooks'
import type { Brand, Network } from '@/lib/types'
import { AssetPicker } from '@/components/AssetPicker'
import { Button } from '@/components/ui/button'
import { Input } from '@/components/ui/input'
import { Label } from '@/components/ui/label'
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from '@/components/ui/select'
import { Sheet, SheetContent, SheetDescription, SheetFooter, SheetHeader, SheetTitle } from '@/components/ui/sheet'
import { ToggleGroup, ToggleGroupItem } from '@/components/ui/toggle-group'
import { Tabs, TabsContent, TabsList, TabsTrigger } from '@/components/ui/tabs'
import { Textarea } from '@/components/ui/textarea'
import { Spinner } from '@/components/ui/spinner'
import {
  emptyForm, fromBrand, routeServerErrors, tabOf, toPayload, validate, type BrandForm, type Errors, type Tab,
} from './brandForm'
import { DateList, Field, MixSliders, NetworkChips, TagInput } from './fields'

function PublishingChannels({ networks, selected, onChange, error }: {
  networks: Network[]
  selected: Partial<Record<Network, string>>
  onChange: (channels: Partial<Record<Network, string>>) => void
  error: (field: string) => string | undefined
}) {
  const prefix = useId()
  const { data, loading, error: loadError, reload } = useResource(api.bufferChannels)
  const postiz = useResource(api.postizChannels)
  return (
    <>
      <p className="text-sm text-muted-foreground">
        With one brand, a blank selection can use the factory default. With multiple brands, select an account to publish.
      </p>
      {loading && <p role="status">Loading Buffer channels…</p>}
      {loadError && (
        <div role="alert">
          <p>{loadError.message}</p>
          <Button type="button" variant="outline" onClick={reload}>Try again</Button>
        </div>
      )}
      {networks.map((network) => {
        const options = [
          ...(data ?? []).filter((channel) => channel.service === network)
            .map((channel) => ({ id: channel.id, name: `Buffer · ${channel.name}` })),
          ...(postiz.data ?? []).filter((channel) => channel.service === network && network !== 'instagram')
            .map((channel) => ({ id: `postiz:${channel.id}`, name: `Postiz · ${channel.name}` })),
        ]
        const saved = selected[network] ?? ''
        const connected = options.some((channel) => channel.id === saved)
        return (
          <Field key={network} id={`${prefix}-${network}`} label={`${networkLabel(network)} publishing account`}
            help={connected ? '✓ Connected' : undefined}
            error={error(`plan.buffer_channels.${network}`)}>
            {(aria) => (
              <select {...aria} className="h-9 w-full rounded-md border bg-background px-3 text-sm"
                value={saved} disabled={loading && postiz.loading}
                onChange={(event) => onChange({ ...selected, [network]: event.target.value })}>
                <option value="">No account selected</option>
                {saved && !connected && <option value={saved} disabled>Saved account unavailable</option>}
                {options.map((channel) => <option key={channel.id} value={channel.id}>{channel.name}</option>)}
              </select>
            )}
          </Field>
        )
      })}
    {(postiz.data || postiz.error) && <section aria-label="Postiz accounts" className="grid gap-2 border-t pt-4">
      <div className="flex flex-wrap items-center gap-2">
        <a className="text-sm font-medium underline underline-offset-4"
          href="https://postiz.lab.internal" target="_blank" rel="noopener noreferrer">
          Connect in Postiz (new tab)
        </a>
        <Button type="button" variant="outline" onClick={postiz.reload} disabled={postiz.loading}>
          Refresh Postiz accounts
        </Button>
      </div>
      {postiz.loading && <p role="status">Loading Postiz accounts…</p>}
      {postiz.error && <p role="status" className="text-sm text-muted-foreground">{postiz.error.message}</p>}
      {postiz.data?.length === 0 && <p className="text-sm text-muted-foreground">No Postiz accounts connected.</p>}
      {!!postiz.data?.length && <p className="text-sm text-muted-foreground">Use Buffer for Instagram. Reels use Telegram handoff.</p>}
    </section>}
    </>
  )
}

const TABS: { id: Tab; label: string }[] = [
  { id: 'look', label: 'Look' },
  { id: 'post', label: 'What to post' },
  { id: 'channels', label: 'Channels' },
  { id: 'advanced', label: 'Advanced' },
]

function KitPreview({ f }: { f: BrandForm }) {
  const accent = /^#(?:[0-9a-f]{3}|[0-9a-f]{6})$/i.test(f.accent) ? f.accent : '#d9ff3f'
  const headline = f.name ? `Made by *${f.name}*` : 'Create once. *Post* everywhere.'
  return (
    <div className="overflow-hidden rounded-lg bg-[#0b0b0d] p-5 text-white ring-1 ring-border" aria-hidden="true">
      <div className="flex items-center justify-between text-[11px] tracking-wide text-white/60 uppercase">
        <span className="rounded-full px-2 py-0.5 font-semibold text-black" style={{ background: accent }}>
          {f.tag || 'New drop'}
        </span>
        <span>{f.logo_asset_id ? `logo #${f.logo_asset_id}` : ''}</span>
      </div>
      <p className="mt-6 text-xl leading-tight font-bold tracking-tight">
        {accentSegments(headline).map((s, i) => (
          <span key={i} style={s.accent ? { color: accent } : undefined}>
            {s.text}
          </span>
        ))}
      </p>
      <div className="mt-6 flex items-center justify-between text-xs">
        <span className="rounded-md px-3 py-1.5 font-semibold text-black" style={{ background: accent }}>
          {f.cta || 'Shop now →'}
        </span>
        <span className="text-white/60">{f.footer || 'yourbrand.com'}</span>
      </div>
    </div>
  )
}

/** Brands remounts this (new key) on every open, so the form always starts from `brand`. */
export function BrandEditor({
  open,
  onOpenChange,
  brand,
  existingNames,
  onSaved,
}: {
  open: boolean
  onOpenChange: (o: boolean) => void
  brand: Brand | null
  existingNames: string[]
  onSaved: () => void
}) {
  const uid = useId()
  const [f, setF] = useState<BrandForm>(() => (brand ? fromBrand(brand) : emptyForm()))
  const [errors, setErrors] = useState<Errors>({})
  const [tab, setTab] = useState<Tab>('look')
  const [saving, setSaving] = useState(false)

  const set = <K extends keyof BrandForm>(k: K, v: BrandForm[K]) => setF((p) => ({ ...p, [k]: v }))
  const err = (k: string) => errors[k]
  const tabHasError = (t: Tab) => Object.keys(errors).some((k) => tabOf(k) === t)
  const isNew = !brand
  const clash = isNew && existingNames.some((n) => n.toLowerCase() === f.name.trim().toLowerCase()) && f.name.trim()

  async function save() {
    const e = validate(f)
    setErrors(e)
    const first = Object.keys(e)[0]
    if (first) {
      setTab(tabOf(first))
      toast.error('Check the highlighted fields.', { description: e[first] })
      // Two frames: the tab panel mounts, then the field carries aria-invalid.
      requestAnimationFrame(() =>
        requestAnimationFrame(() =>
          document
            .querySelector<HTMLElement>('[data-slot="sheet-content"] [aria-invalid="true"], [data-slot="sheet-content"] [data-invalid="true"] button')
            ?.focus(),
        ),
      )
      return
    }
    setSaving(true)
    try {
      await api.saveBrand(toPayload(f))
      toast.success(`Saved ${f.name.trim()}.`, { description: 'New posts and designs use these settings.' })
      onOpenChange(false)
      onSaved()
    } catch (x) {
      const ae = x instanceof ApiError ? x : new ApiError('Could not save.', 0)
      const fields = routeServerErrors(ae.fields)
      if (Object.keys(fields).length) {
        setErrors(fields)
        setTab(tabOf(Object.keys(fields)[0]))
      }
      toast.error('Not saved.', { description: ae.message })
    } finally {
      setSaving(false)
    }
  }

  const id = (s: string) => `${uid}-${s}`
  return (
    <Sheet open={open} onOpenChange={onOpenChange}>
      <SheetContent className="w-full gap-0 p-0 sm:max-w-xl">
        <SheetHeader className="border-b px-6 py-4">
          <SheetTitle>{isNew ? 'New brand' : `Edit ${brand.name}`}</SheetTitle>
          <SheetDescription>Every design and autopilot post uses these settings.</SheetDescription>
        </SheetHeader>
        <form
          className="flex min-h-0 flex-1 flex-col"
          noValidate
          onSubmit={(e) => {
            e.preventDefault()
            void save()
          }}
        >
          <Tabs value={tab} onValueChange={(v) => setTab(v as Tab)} className="flex min-h-0 flex-1 flex-col gap-0">
            <div className="overflow-x-auto overflow-y-hidden scrollbar-none border-b px-6 py-3">
              <TabsList>
                {TABS.map((t) => (
                  <TabsTrigger key={t.id} value={t.id} className="relative">
                    {t.label}
                    {tabHasError(t.id) && (
                      <>
                        <span className="ml-0.5 size-1.5 rounded-full bg-destructive" aria-hidden="true" />
                        <span className="sr-only"> (has a problem)</span>
                      </>
                    )}
                  </TabsTrigger>
                ))}
              </TabsList>
            </div>
            <div className="min-h-0 flex-1 overflow-y-auto px-6 py-5">
              <TabsContent value="look" className="grid gap-5">
                <Field id={id('name')} label="Brand name" error={err('name')} help={isNew ? (clash ? 'A brand with this name exists. Saving updates it.' : 'Shown on cards and in Review.') : 'The name is how the factory finds this brand, so it cannot be changed here.'}>
                  {(a) => <Input {...a} value={f.name} maxLength={60} readOnly={!isNew} onChange={(e) => set('name', e.target.value)} autoComplete="off" />}
                </Field>
                <Field id={id('tone')} label="Voice" help="How the writer should sound, in a few words." error={err('tone')}>
                  {(a) => <Textarea {...a} rows={3} value={f.tone} onChange={(e) => set('tone', e.target.value)} placeholder="warm, premium, short sentences" />}
                </Field>
                <KitPreview f={f} />
                <Field id={id('accent')} label="Accent colour" help="Used for highlighted words, tags and buttons." error={err('kit.accent')}>
                  {(a) => (
                    <div className="flex items-center gap-2">
                      <input
                        type="color"
                        aria-label="Pick accent colour"
                        value={/^#[0-9a-f]{6}$/i.test(f.accent) ? f.accent : '#d9ff3f'}
                        onChange={(e) => set('accent', e.target.value)}
                        className="h-9 w-12 shrink-0 cursor-pointer rounded-md border border-input bg-transparent p-1"
                      />
                      <Input {...a} value={f.accent} onChange={(e) => set('accent', e.target.value.trim())} placeholder="#d9ff3f" maxLength={7} className="max-w-36 font-mono" />
                    </div>
                  )}
                </Field>
                <div className="grid gap-5 sm:grid-cols-2">
                  <Field id={id('tag')} label="Tag line" error={err('kit.tag')}>
                    {(a) => <Input {...a} value={f.tag} maxLength={40} onChange={(e) => set('tag', e.target.value)} placeholder="New drop" />}
                  </Field>
                  <Field id={id('cta')} label="Button text" error={err('kit.cta')}>
                    {(a) => <Input {...a} value={f.cta} maxLength={40} onChange={(e) => set('cta', e.target.value)} placeholder="Shop now →" />}
                  </Field>
                </div>
                <Field id={id('footer')} label="Footer" error={err('kit.footer')}>
                  {(a) => <Input {...a} value={f.footer} maxLength={60} onChange={(e) => set('footer', e.target.value)} placeholder="yourbrand.com" />}
                </Field>
                <Field id={id('logo')} label="Logo" help="Shown in the top corner of every design." error={err('kit.logo_asset_id')}>
                  {(a) => (
                    <AssetPicker
                      id={a.id}
                      describedBy={a['aria-describedby']}
                      invalid={!!a['aria-invalid']}
                      value={f.logo_asset_id}
                      onChange={(v) => set('logo_asset_id', v)}
                      label="Choose a logo"
                      brand={f.name || undefined}
                      emptyLabel="No logo"
                    />
                  )}
                </Field>
              </TabsContent>

              <TabsContent value="post" className="grid gap-6">
                <div className="grid gap-2">
                  <Label id={id('mode-label')}>Autopilot</Label>
                  <ToggleGroup
                    type="single"
                    variant="outline"
                    aria-labelledby={id('mode-label')}
                    aria-describedby={id('mode-help')}
                    className="w-full"
                    value={!f.autopilot ? 'off' : f.dry_run ? 'test' : 'on'}
                    onValueChange={(v) => {
                      if (!v) return // a single-choice group never clears
                      set('autopilot', v !== 'off')
                      set('dry_run', v !== 'on')
                    }}
                  >
                    <ToggleGroupItem value="off" className="h-11 flex-1">Off</ToggleGroupItem>
                    <ToggleGroupItem value="test" className="h-11 flex-1">Test run</ToggleGroupItem>
                    <ToggleGroupItem value="on" className="h-11 flex-1">On</ToggleGroupItem>
                  </ToggleGroup>
                  <p id={id('mode-help')} className="flex items-start gap-2 rounded-lg bg-muted p-3 text-sm text-muted-foreground">
                    <Info className="mt-0.5 size-4 shrink-0" aria-hidden="true" />
                    {!f.autopilot
                      ? 'Off: autopilot makes nothing for this brand.'
                      : f.dry_run
                        ? `Test run: makes up to ${f.per_day || 0} draft${f.per_day === 1 ? '' : 's'} a day that stay here as ideas. Nothing reaches Review or any channel.`
                        : `On: makes up to ${f.per_day || 0} post${f.per_day === 1 ? '' : 's'} a day. Each one waits for you in Review; nothing posts until you approve it.`}
                  </p>
                </div>
                <Field id={id('pillars')} label="Topics to post about" help="Press Enter after each one. Up to 5." error={err('plan.pillars')}>
                  {(a) => <TagInput id={a.id} describedBy={a['aria-describedby']} invalid={!!a['aria-invalid']} value={f.pillars} onChange={(v) => set('pillars', v)} placeholder="e.g. product tips" />}
                </Field>
                <div className="grid gap-2">
                  <span id={id('nets')} className="text-sm font-medium">Where to post</span>
                  <NetworkChips
                    value={f.networks}
                    onChange={(v) => set('networks', v)}
                    labelledBy={id('nets')}
                    describedBy={err('plan.networks') ? id('nets-err') : undefined}
                    invalid={!!err('plan.networks')}
                  />
                  {err('plan.networks') && (
                    <p id={id('nets-err')} role="alert" className="text-sm font-medium text-destructive">
                      {err('plan.networks')}
                    </p>
                  )}
                </div>
                <div className="grid gap-5">
                  <Field id={id('perday')} label="Posts per day" help="0 means none." error={err('plan.per_day')}>
                    {(a) => <Input {...a} type="number" inputMode="numeric" min={0} max={5} value={f.per_day} onChange={(e) => set('per_day', Number(e.target.value))} />}
                  </Field>
                </div>
                <MixSliders value={f.mix} onChange={(m) => set('mix', m)} error={err('plan.mix')} />
                <Field
                  id={id('facts')}
                  label="Facts and numbers"
                  help="True statements posts may quote, e.g. “500 shops use us”. Press Enter after each. Without facts, posts use no numbers."
                  error={err('plan.facts')}
                >
                  {(a) => <TagInput id={a.id} describedBy={a['aria-describedby']} invalid={!!a['aria-invalid']} value={f.facts} onChange={(v) => set('facts', v)} placeholder="e.g. Founded in 2020" />}
                </Field>
                <Field id={id('blackout')} label="Days to skip" help="Holidays or quiet days. Autopilot makes nothing on these days." error={err('plan.blackout')}>
                  {(a) => <DateList id={a.id} describedBy={a['aria-describedby']} value={f.blackout} onChange={(v) => set('blackout', v)} />}
                </Field>
              </TabsContent>

              <TabsContent value="advanced" className="grid gap-6">
                <p className="text-sm text-muted-foreground">
                  Optional. The defaults work for most brands.
                </p>
                <div className="grid gap-5 sm:grid-cols-2">
                  <Field id={id('maxq')} label="Review queue limit" help="Stop making posts when this many wait for you." error={err('plan.max_queue')}>
                    {(a) => <Input {...a} type="number" inputMode="numeric" min={1} max={50} value={f.max_queue} onChange={(e) => set('max_queue', Number(e.target.value))} />}
                  </Field>
                </div>
                <div className="grid gap-5 sm:grid-cols-2">
                  <div className="grid gap-1.5">
                    <Label htmlFor={id('tier')}>Spend level</Label>
                    <Select value={f.tier} onValueChange={(v) => set('tier', v as BrandForm['tier'])}>
                      <SelectTrigger id={id('tier')} className="w-full">
                        <SelectValue />
                      </SelectTrigger>
                      <SelectContent>
                        <SelectItem value="local">Local only</SelectItem>
                        <SelectItem value="free">Free services</SelectItem>
                        <SelectItem value="paid">Paid services</SelectItem>
                      </SelectContent>
                    </Select>
                  </div>
                  <Field id={id('budget')} label="Monthly budget (USD)" error={err('plan.monthly_budget_usd')}>
                    {(a) => <Input {...a} type="number" inputMode="decimal" min={0} max={1000} step={1} value={f.monthly_budget_usd} onChange={(e) => set('monthly_budget_usd', Number(e.target.value))} />}
                  </Field>
                </div>

              </TabsContent>

              <TabsContent value="channels" className="grid gap-6">
                {err('plan.buffer_channels') && <p role="alert" className="text-meta font-medium text-destructive">{err('plan.buffer_channels')}</p>}
                {f.networks.length === 0 ? (
                  <div className="rounded-lg border border-dashed p-6 text-center text-muted-foreground">
                    Pick where to post in <button type="button" className="font-medium text-foreground underline underline-offset-4" onClick={() => setTab('post')}>What to post</button> to set publishing accounts.
                  </div>
                ) : (
                  <PublishingChannels networks={f.networks} selected={f.channels} error={err}
                    onChange={(channels) => set('channels', channels)} />
                )}
              </TabsContent>

            </div>
          </Tabs>
          <SheetFooter className="flex-row justify-end gap-2 border-t px-6 py-4">
            <Button type="button" variant="ghost" onClick={() => onOpenChange(false)}>
              Cancel
            </Button>
            <Button type="submit" disabled={saving} className="min-w-28">
              {saving && <Spinner role={undefined} aria-hidden="true" />}
              {saving ? 'Saving…' : 'Save brand'}
            </Button>
          </SheetFooter>
        </form>
      </SheetContent>
    </Sheet>
  )
}
