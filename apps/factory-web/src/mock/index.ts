// VITE_MOCK=1 only: realistic fake data so the UI can be viewed and screenshotted without the
// factory cookie. Never bundled in a normal build (main.tsx imports it behind the env flag).
import type {
  AssetRow, Brand, ContentRow, HomeData, ReviewItem, ReviewQueue,
} from '@/lib/types'

const now = Date.now()
const ago = (min: number) => new Date(now - min * 60_000).toISOString()

function poster(opts: { w: number; h: number; accent: string; bg: string; tag: string; lines: string[]; hi: number; cta: string; foot: string; photo?: boolean }): string {
  const { w, h, accent, bg, tag, lines, hi, cta, foot, photo } = opts
  const fs = Math.round(w * 0.085)
  const top = h * 0.5 - (lines.length * fs * 1.08) / 2
  const text = lines
    .map((l, i) => `<text x="${w * 0.08}" y="${top + i * fs * 1.08}" font-size="${fs}" font-weight="800" fill="${i === hi ? accent : '#fff'}" font-family="Inter, Arial, sans-serif" letter-spacing="-1">${l}</text>`)
    .join('')
  const photoLayer = photo
    ? `<defs><radialGradient id="g" cx="70%" cy="25%" r="85%"><stop offset="0" stop-color="#6b5a4a"/><stop offset=".55" stop-color="#2a2420"/><stop offset="1" stop-color="${bg}"/></radialGradient></defs><rect width="100%" height="100%" fill="url(#g)"/><circle cx="${w * 0.72}" cy="${h * 0.28}" r="${w * 0.22}" fill="#c9a27a" opacity=".35"/><rect x="${w * 0.52}" y="${h * 0.18}" width="${w * 0.36}" height="${h * 0.22}" rx="${w * 0.04}" fill="#e9d6c0" opacity=".25"/>`
    : `<rect width="100%" height="100%" fill="${bg}"/><circle cx="${w * 0.95}" cy="${h * 0.05}" r="${w * 0.45}" fill="${accent}" opacity=".08"/>`
  const svg = `<svg xmlns="http://www.w3.org/2000/svg" width="${w}" height="${h}" viewBox="0 0 ${w} ${h}">${photoLayer}
<rect x="${w * 0.08}" y="${h * 0.07}" width="${tag.length * w * 0.022 + w * 0.06}" height="${w * 0.055}" rx="${w * 0.0275}" fill="${accent}"/>
<text x="${w * 0.11}" y="${h * 0.07 + w * 0.038}" font-size="${w * 0.03}" font-weight="700" fill="#111" font-family="Inter, Arial, sans-serif">${tag.toUpperCase()}</text>
${text}
<rect x="${w * 0.08}" y="${h * 0.84}" width="${cta.length * w * 0.024 + w * 0.08}" height="${w * 0.085}" rx="${w * 0.02}" fill="${accent}"/>
<text x="${w * 0.12}" y="${h * 0.84 + w * 0.055}" font-size="${w * 0.034}" font-weight="700" fill="#111" font-family="Inter, Arial, sans-serif">${cta}</text>
<text x="${w * 0.92}" y="${h * 0.84 + w * 0.055}" text-anchor="end" font-size="${w * 0.028}" fill="#ffffffaa" font-family="Inter, Arial, sans-serif">${foot}</text></svg>`
  return 'data:image/svg+xml;charset=utf-8,' + encodeURIComponent(svg)
}

const NW = { accent: '#d9ff3f', bg: '#0c0d0a', foot: 'northwind.coffee' }
const AM = { accent: '#ff8a5b', bg: '#120d0b', foot: 'ateliermira.com' }

const brands: Brand[] = [
  {
    id: 1,
    name: 'Northwind Coffee',
    tone: 'warm, confident, short sentences',
    kit: { accent: '#d9ff3f', tag: 'New roast', cta: 'Order now →', footer: 'northwind.coffee', logo_asset_id: null },
    plan: {
      pillars: ['brewing tips', 'origin stories', 'new roasts'],
      networks: ['instagram', 'linkedin'],
      buffer_channels: { instagram: '64f0a1b2c3' },
      per_day: 2,
      mix: { design: 70, reel: 20, text: 10 },
      max_queue: 10,
      autopilot: true,
      dry_run: false,
      blackout: ['2026-12-25'],
      tier: 'free',
      monthly_budget_usd: 0,
    },
  },
  {
    id: 2,
    name: 'Atelier Mira',
    tone: 'calm, premium, a little playful',
    kit: { accent: '#ff8a5b', tag: 'Studio', cta: 'Book a visit', footer: 'ateliermira.com', logo_asset_id: null },
    plan: {
      pillars: ['craft', 'behind the scenes'],
      networks: ['instagram', 'pinterest'],
      buffer_channels: {},
      per_day: 1,
      mix: { design: 60, reel: 30, text: 10 },
      max_queue: 8,
      autopilot: true,
      dry_run: true,
      blackout: [],
      tier: 'local',
      monthly_budget_usd: 0,
    },
  },
]

let lessons = [
  { id: 'l1', title: 'Avoid: too salesy in the first line', body: '', tags: ['reject'], source: 'review', created_at: ago(300) },
  { id: 'l2', title: 'Short questions in the first line get more replies', body: '', tags: [], source: 'human', created_at: ago(2000) },
]

let review: ReviewItem[] = [
  {
    key: 'content:1b1f0a62-6d65-4e51-9c3e-1b0e4a7f0001', kind: 'content', id: '1b1f0a62-6d65-4e51-9c3e-1b0e4a7f0001',
    brand: 'Northwind Coffee', title: 'Slow mornings, *better* coffee',
    text: 'Our new Ethiopia Guji roast is here: bright, floral, a little like blueberries.\n\nBrew it at 94 °C, 1:16, and give it four minutes. Your mornings will thank you.',
    network: 'instagram', format: 'design', autopilot: true, created_at: ago(18),
    quality: { score: 8.4, fix: 'Name the farm in the first line.' },
    media: { url: poster({ w: 1080, h: 1350, ...NW, tag: 'New roast', lines: ['Slow mornings,', 'better', 'coffee.'], hi: 1, cta: 'Order now →' }), kind: 'image', width: 1080, height: 1350 },
  },
  {
    key: 'content:1b1f0a62-6d65-4e51-9c3e-1b0e4a7f0002', kind: 'content', id: '1b1f0a62-6d65-4e51-9c3e-1b0e4a7f0002',
    brand: 'Atelier Mira', title: 'Made by hand, *one* at a time',
    text: 'Every vase in the autumn collection is thrown, trimmed and glazed in our studio. No two are the same.',
    network: 'instagram', format: 'design', autopilot: true, created_at: ago(64),
    media: { url: poster({ w: 1080, h: 1920, ...AM, tag: 'Studio', lines: ['Made by', 'hand,', 'one at', 'a time.'], hi: 2, cta: 'Book a visit', photo: true }), kind: 'image', width: 1080, height: 1920 },
  },
  {
    key: 'content:1b1f0a62-6d65-4e51-9c3e-1b0e4a7f0003', kind: 'content', id: '1b1f0a62-6d65-4e51-9c3e-1b0e4a7f0003',
    brand: 'Northwind Coffee', title: 'Three brewing mistakes we all make',
    text: '1. Water too hot. 2. Grind too fine for a French press. 3. Old beans. Fix one this week and taste the difference.\n\nWhich one are you guilty of?',
    network: 'linkedin', format: 'text', autopilot: true, created_at: ago(140), media: null,
    quality: { score: 6.2, fix: 'Open with the most common mistake, not a list.' },
  },
  {
    key: 'asset:41', kind: 'asset', id: '41', brand: 'Northwind Coffee', title: 'Fresh *beans*, every Monday',
    text: 'Roasted Friday, at your door Monday.', network: null, format: 'design', autopilot: false, created_at: ago(220),
    media: { url: poster({ w: 1080, h: 1080, ...NW, tag: 'Weekly', lines: ['Fresh beans,', 'every', 'Monday.'], hi: 0, cta: 'Subscribe' }), kind: 'image', width: 1080, height: 1080 },
  },
  {
    key: 'draft:12', kind: 'draft', id: '12', brand: 'Atelier Mira', title: 'Studio open day announcement',
    text: 'This Saturday from 10 to 4 the studio doors are open. Come see the wheel spin, pick up a seconds piece, and have a coffee with us.',
    network: null, format: 'text', autopilot: false, created_at: ago(300), media: null,
  },
  {
    key: 'content:1b1f0a62-6d65-4e51-9c3e-1b0e4a7f0004', kind: 'content', id: '1b1f0a62-6d65-4e51-9c3e-1b0e4a7f0004',
    brand: 'Atelier Mira', title: 'Glaze *notes*: the autumn palette',
    text: 'Rust, oat and deep moss. The three glazes behind this season, and why we keep coming back to them.',
    network: 'pinterest', format: 'design', autopilot: false, created_at: ago(1500),
    media: { url: poster({ w: 1080, h: 1350, ...AM, tag: 'Palette', lines: ['Glaze notes:', 'the autumn', 'palette.'], hi: 0, cta: 'See more' }), kind: 'image', width: 1080, height: 1350 },
  },
]

const assets: AssetRow[] = review
  .filter((r) => r.media)
  .map((r, i) => ({
    id: 40 + i, brand: r.brand ?? '', prompt: `[design:bold] ${r.title} | ${r.text.slice(0, 60)}`,
    file: `cf_${i}.png`, url: r.media!.url, status: i % 3 === 2 ? 'pending' : 'approved',
  }))

const queueOf = (items: ReviewItem[]): ReviewQueue => ({
  items,
  errors: [],
  limit: 200,
  total: items.length,
  has_more: false,
  sources: {
    posts: { total: items.filter((i) => i.kind === 'content').length, shown: items.filter((i) => i.kind === 'content').length, has_more: false },
    images: { total: items.filter((i) => i.kind === 'asset').length, shown: items.filter((i) => i.kind === 'asset').length, has_more: false },
    texts: { total: items.filter((i) => i.kind === 'draft').length, shown: items.filter((i) => i.kind === 'draft').length, has_more: false },
  },
})

const home = (): HomeData => ({
  workspace: 'Lab',
  kpis: { pipeline: 14, waiting: review.length, scheduled: 3, published: 27, spend: { minor: 0, currency: 'USD', multi: false } },
  brands: [
    { id: 1, name: 'Northwind Coffee', accent: '#d9ff3f', state: 'on', per_day: 2, networks: ['instagram', 'linkedin'], waiting: 3, last_run: { at: ago(18), outcome: 'made', detail: 'design for instagram (new roasts)' } },
    { id: 2, name: 'Atelier Mira', accent: '#ff8a5b', state: 'dry_run', per_day: 1, networks: ['instagram', 'pinterest'], waiting: 3, last_run: { at: ago(64), outcome: 'skipped', detail: 'review queue is full (8 waiting)' } },
    { id: 3, name: 'Field Notes', accent: null, state: 'off', per_day: 0, networks: [], waiting: 0, last_run: null },
  ],
  activity: [
    { type: 'autopilot', at: ago(18), brand: 'Northwind Coffee', outcome: 'made', title: '', detail: 'design for instagram (new roasts)' },
    { type: 'approval', at: ago(42), brand: 'Northwind Coffee', outcome: 'approved', title: 'Cold brew season is over', detail: '' },
    { type: 'publication', at: ago(95), brand: 'Northwind Coffee', outcome: 'confirmed', title: 'Meet our roaster, Lena', detail: 'linkedin' },
    { type: 'publication', at: ago(180), brand: 'Atelier Mira', outcome: 'scheduled', title: 'Saturday open studio', detail: 'instagram' },
    { type: 'approval', at: ago(260), brand: 'Atelier Mira', outcome: 'rejected', title: 'Ten facts about clay', detail: '' },
  ],
  errors: [],
})

const content: ContentRow[] = [
  ['Holiday blend teaser', 1, 'ideation', 'instagram'], ['Behind the kiln', 2, 'ideation', 'pinterest'],
  ['Grind size, explained', 1, 'producing', 'instagram'], ['Slow mornings, better coffee', 1, 'review', 'instagram'],
  ['Made by hand, one at a time', 2, 'review', 'instagram'], ['Three brewing mistakes', 1, 'review', 'linkedin'],
  ['Saturday open studio', 2, 'scheduled', 'instagram'], ['Origin trip: Guji', 1, 'scheduled', 'linkedin'],
  ['Meet our roaster, Lena', 1, 'published', 'linkedin'], ['The autumn glazes', 2, 'published', 'pinterest'],
].map(([title, brand, status, channel], i) => ({
  content_version_id: `00000000-0000-4000-8000-${String(i).padStart(12, '0')}`, brand_id: brand as number,
  title: title as string, script: '', channel: channel as string, status: status as ContentRow['status'],
  version: 1, asset_ids: [], created_at: ago(60 * (i + 1)), updated_at: ago(30 * (i + 1)),
}))

const json = (data: unknown, status = 200) =>
  new Response(JSON.stringify(data), { status, headers: { 'Content-Type': 'application/json' } })
const wait = (ms: number) => new Promise((r) => setTimeout(r, ms))

let automationPaused = false

export async function mockFetch(input: string, init?: RequestInit): Promise<Response> {
  const url = new URL(input, 'http://mock')
  const method = (init?.method ?? 'GET').toUpperCase()
  const p = url.pathname
  await wait(method === 'GET' ? 250 : 400)
  if (p === '/api/home') return json(home())
  if (p === '/api/automation/pause') {
    if (method === 'PUT') automationPaused = JSON.parse(String(init?.body)).paused
    return json({ paused: automationPaused })
  }
  if (p === '/api/review') return json(queueOf(review))
  if (p === '/brands' && method === 'GET') return json(brands)
  if (p === '/brands/buffer-channels' && method === 'GET') {
    return json([{ id: '64f0a1b2c3', service: 'instagram', name: 'Studio Instagram' }])
  }
  if (p === '/brands/postiz-channels' && method === 'GET') {
    return json([{ id: 'demo-linkedin', service: 'linkedin', name: 'Studio LinkedIn' }])
  }
  if (p === '/brands' && method === 'POST') {
    const b = JSON.parse(String(init?.body ?? '{}')) as Brand
    const i = brands.findIndex((x) => x.name === b.name)
    if (i >= 0) brands[i] = { ...brands[i], ...b }
    else brands.push({ ...b, id: brands.length + 1 })
    return json({ id: i >= 0 ? brands[i].id : brands.length, name: b.name })
  }
  if (p === '/assets') return json(assets.filter((a) => a.status === url.searchParams.get('status')))
  if (p === '/creator/content') return json(content)
  if (p === '/creator/learning' && method === 'GET') return json(lessons)
  if (p === '/creator/learning' && method === 'POST') {
    const b = JSON.parse(String(init?.body ?? '{}'))
    const note = { id: String(Date.now()), title: b.title, body: '', tags: [], source: 'human', created_at: new Date().toISOString() }
    lessons = [note, ...lessons]
    return json({ note }, 201)
  }
  if (p.startsWith('/creator/learning/') && method === 'DELETE') {
    lessons = lessons.filter((n) => n.id !== decodeURIComponent(p.split('/').pop() ?? ''))
    return json({ deleted: true })
  }
  if (p === '/creator/autopilot/run') {
    await wait(1200)
    return json({ paused: false, brands: [{ brand: 'Northwind Coffee', outcome: 'skipped', detail: 'daily limit reached' }] })
  }
  if (p === '/creator/design/preview') {
    const d = JSON.parse(String(init?.body ?? '{}'))
    const size = d.size === 'story' ? [1080, 1920] : d.size === 'square' ? [1080, 1080] : [1080, 1350]
    const b = brands.find((x) => x.name === d.brand)
    const lines = String(d.headline || 'Your headline').replace(/\*/g, '').split(' ').reduce<string[]>((acc, w, i) => {
      if (i % 2 === 0) acc.push(w)
      else acc[acc.length - 1] += ' ' + w
      return acc
    }, [])
    const url = poster({ w: size[0], h: size[1], accent: b?.kit.accent || '#d9ff3f', bg: d.template === 'minimal' ? '#f4f1ea' : '#0c0d0a', tag: b?.kit.tag || 'New', lines, hi: 0, cta: d.cta || b?.kit.cta || 'Learn more', foot: b?.kit.footer || '', photo: d.template === 'photo' || d.template === 'split' })
    const blob = await (await fetch(url)).blob()
    return new Response(blob, { status: 200, headers: { 'Content-Type': blob.type } })
  }
  if (p === '/creator/design') {
    const d = JSON.parse(String(init?.body ?? '{}'))
    const size = d.size === 'story' ? [1080, 1920] : d.size === 'square' ? [1080, 1080] : [1080, 1350]
    const b = brands.find((x) => x.name === d.brand)
    const words = String(d.headline || 'Untitled').split(' ')
    const lines: string[] = []
    for (let i = 0; i < words.length; i += 2) lines.push(words.slice(i, i + 2).join(' ').replace(/\*/g, ''))
    const hi = Math.max(0, lines.findIndex((_, i) => /\*/.test(words.slice(i * 2, i * 2 + 2).join(' '))))
    const url = poster({ w: size[0], h: size[1], accent: b?.kit.accent || '#d9ff3f', bg: '#0c0d0a', tag: b?.kit.tag || 'New', lines, hi, cta: d.cta || b?.kit.cta || 'Learn more', foot: b?.kit.footer || '', photo: d.template === 'photo' })
    return json({ asset_id: 99, file: 'cf_99.png', url, seconds: 2.8 })
  }
  const decide = /^\/creator\/(approve|reject)\/(.+)$/.exec(p) ?? /^\/(assets|drafts)\/(\d+)\/review$/.exec(p)
  if (decide && method === 'POST') {
    review = review.filter((r) => r.id !== decodeURIComponent(decide[2]))
    return json({ status: 'ok' })
  }
  return json({ detail: 'not found' }, 404)
}
