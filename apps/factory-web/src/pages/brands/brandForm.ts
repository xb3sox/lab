import type { Brand, BrandIn, Mix, MixKey, Network } from '@/lib/types'
import { NETWORKS } from '@/lib/types'

export interface BrandForm {
  name: string
  tone: string
  accent: string
  tag: string
  cta: string
  footer: string
  logo_asset_id: number | null
  pillars: string[]
  networks: Network[]
  channels: Partial<Record<Network, string>>
  per_day: number
  mix: Mix
  max_queue: number
  blackout: string[]
  facts: string[]
  tier: 'local' | 'free' | 'paid'
  monthly_budget_usd: number
  autopilot: boolean
  dry_run: boolean
}

export type Tab = 'look' | 'post' | 'channels' | 'advanced'
export type Errors = Record<string, string>

export const MIX_KEYS: MixKey[] = ['design', 'reel', 'text']
export const DEFAULT_MIX: Mix = { design: 70, reel: 20, text: 10 }
const HEX = /^#(?:[0-9a-fA-F]{3}|[0-9a-fA-F]{6})$/
const CHANNEL = /^[A-Za-z0-9_-]{1,64}$/
const DATE = /^\d{4}-\d{2}-\d{2}$/

export function emptyForm(): BrandForm {
  return {
    name: '', tone: '', accent: '', tag: '', cta: '', footer: '', logo_asset_id: null,
    pillars: [], networks: [], channels: {}, per_day: 0, mix: { ...DEFAULT_MIX }, max_queue: 10,
    blackout: [], facts: [], tier: 'free', monthly_budget_usd: 0, autopilot: false, dry_run: true,
  }
}

function num(v: unknown, d: number): number {
  const n = typeof v === 'number' ? v : Number(v)
  return Number.isFinite(n) ? n : d
}

export function fromBrand(b: Brand): BrandForm {
  const p = b.plan ?? {}
  const k = b.kit ?? {}
  const mix = p.mix && MIX_KEYS.every((x) => typeof p.mix?.[x] === 'number') ? { ...p.mix } : { ...DEFAULT_MIX }
  const networks = (p.networks ?? []).filter((n): n is Network => NETWORKS.includes(n as Network))
  return {
    name: b.name,
    tone: b.tone ?? '',
    accent: k.accent ?? '',
    tag: k.tag ?? '',
    cta: k.cta ?? '',
    footer: k.footer ?? '',
    logo_asset_id: k.logo_asset_id ?? null,
    pillars: [...(p.pillars ?? [])],
    networks,
    channels: {
      ...(p.buffer_channels ?? {}),
      ...Object.fromEntries(Object.entries(p.postiz_channels ?? {}).map(([network, id]) => [network, `postiz:${id}`])),
    },
    per_day: num(p.per_day, 0),
    mix,
    max_queue: num(p.max_queue, 10),
    blackout: [...(p.blackout ?? [])],
    facts: [...(p.facts ?? [])],
    tier: p.tier ?? 'free',
    monthly_budget_usd: num(p.monthly_budget_usd, 0),
    autopilot: !!p.autopilot,
    dry_run: p.dry_run ?? true,
  }
}

export function mixTotal(mix: Mix): number {
  return MIX_KEYS.reduce((s, k) => s + (mix[k] || 0), 0)
}

/**
 * Set one share and move the other two so the total stays 100. The others keep their relative
 * size; when both are 0 they split what is left evenly. Integers only.
 */
export function rebalance(mix: Mix, key: MixKey, value: number): Mix {
  const v = Math.max(0, Math.min(100, Math.round(value)))
  const others = MIX_KEYS.filter((k) => k !== key)
  const rest = 100 - v
  const [a, b] = others
  const sum = (mix[a] || 0) + (mix[b] || 0)
  let na = sum > 0 ? Math.round((rest * (mix[a] || 0)) / sum) : Math.round(rest / 2)
  na = Math.max(0, Math.min(rest, na))
  return { ...mix, [key]: v, [a]: na, [b]: rest - na } as Mix
}

function realDate(d: string): boolean {
  if (!DATE.test(d)) return false
  const [y, m, day] = d.split('-').map(Number)
  const dt = new Date(Date.UTC(y, m - 1, day))
  return dt.getUTCFullYear() === y && dt.getUTCMonth() === m - 1 && dt.getUTCDate() === day
}

/** Same rules as brandplan.BrandPlan + main.BrandKit, in plain words. Keys match API field paths. */
export function validate(f: BrandForm): Errors {
  const e: Errors = {}
  if (!f.name.trim()) e.name = 'Give the brand a name.'
  else if (f.name.trim().length > 60) e.name = 'Keep the name under 60 characters.'
  if (f.accent && !HEX.test(f.accent)) e['kit.accent'] = 'Use a hex colour like #d9ff3f.'
  if (f.tag.length > 40) e['kit.tag'] = 'Keep the tag under 40 characters.'
  if (f.cta.length > 40) e['kit.cta'] = 'Keep the button text under 40 characters.'
  if (f.footer.length > 60) e['kit.footer'] = 'Keep the footer under 60 characters.'
  if (f.logo_asset_id != null && (!Number.isInteger(f.logo_asset_id) || f.logo_asset_id < 1)) {
    e['kit.logo_asset_id'] = 'Pick an image from your assets.'
  }
  if (f.pillars.length > 5) e['plan.pillars'] = 'Up to 5 topics.'
  else if (f.pillars.some((p) => !p.trim() || p.trim().length > 60)) e['plan.pillars'] = 'Each topic must be 1–60 characters.'
  if (!Number.isInteger(f.per_day) || f.per_day < 0 || f.per_day > 5) e['plan.per_day'] = 'Choose 0 to 5 posts a day.'
  if (!Number.isInteger(f.max_queue) || f.max_queue < 1 || f.max_queue > 50) e['plan.max_queue'] = 'Choose 1 to 50.'
  if (MIX_KEYS.some((k) => f.mix[k] < 0 || f.mix[k] > 100)) e['plan.mix'] = 'Each share must be 0–100%.'
  else if (mixTotal(f.mix) !== 100) e['plan.mix'] = `The mix must add up to 100% (now ${mixTotal(f.mix)}%).`
  const bad = f.blackout.find((d) => !realDate(d))
  if (bad) e['plan.blackout'] = `${bad} is not a real date (YYYY-MM-DD).`
  if (f.blackout.length > 60) e['plan.blackout'] = 'Up to 60 days to skip.'
  if (f.facts.length > 10) e['plan.facts'] = 'Up to 10 facts.'
  else if (f.facts.some((x) => x.trim().length > 160)) e['plan.facts'] = 'Each fact must be 160 characters or fewer.'
  if (!(f.monthly_budget_usd >= 0 && f.monthly_budget_usd <= 1000)) e['plan.monthly_budget_usd'] = 'Choose 0 to 1000 USD.'
  for (const n of f.networks) {
    const c = (f.channels[n] ?? '').trim()
    if (c && !CHANNEL.test(c.replace(/^postiz:/, ''))) e[`plan.buffer_channels.${n}`] = 'Letters, digits, - or _ only (up to 64).'
  }
  return e
}

export function tabOf(field: string): Tab {
  if (field === 'name' || field === 'tone' || field.startsWith('kit')) return 'look'
  if (field.startsWith('plan.buffer_channels')) return 'channels'
  if (
    field === 'plan.max_queue' ||
    field === 'plan.tier' ||
    field === 'plan.monthly_budget_usd'
  )
    return 'advanced'
  if (field.startsWith('plan')) return 'post'
  return 'look'
}

/** Server messages for "plan" as a whole (model validator) name the network; route them to Channels. */
export function routeServerErrors(fields: Errors): Errors {
  const out: Errors = {}
  for (const [k, v] of Object.entries(fields)) {
    if (k === 'plan' && /channel/i.test(v)) out['plan.buffer_channels'] = v
    else out[k] = v
  }
  return out
}

export function toPayload(f: BrandForm): BrandIn {
  const nets = NETWORKS.filter((n) => f.networks.includes(n))
  const channels: Partial<Record<Network, string>> = {}
  const postizChannels: Partial<Record<Network, string>> = {}
  for (const n of nets) {
    const c = (f.channels[n] ?? '').trim()
    if (c.startsWith('postiz:')) postizChannels[n] = c.slice('postiz:'.length)
    else if (c) channels[n] = c
  }
  const opt = (s: string) => (s.trim() ? s.trim() : null)
  return {
    name: f.name.trim(),
    tone: f.tone.trim(),
    kit: {
      accent: opt(f.accent),
      tag: opt(f.tag),
      cta: opt(f.cta),
      footer: opt(f.footer),
      logo_asset_id: f.logo_asset_id,
    },
    plan: {
      pillars: f.pillars.map((p) => p.trim()).filter(Boolean),
      networks: nets,
      buffer_channels: channels,
      postiz_channels: postizChannels,
      per_day: f.per_day,
      mix: { design: f.mix.design, reel: f.mix.reel, text: f.mix.text },
      max_queue: f.max_queue,
      autopilot: f.autopilot,
      dry_run: f.dry_run,
      blackout: [...new Set(f.blackout)],
      facts: f.facts.map((x) => x.trim()).filter(Boolean),
      tier: f.tier,
      monthly_budget_usd: f.monthly_budget_usd,
    },
  }
}
