// Shapes returned by the content-factory JSON API (see apps/content-factory/*.py).

export type Network = 'linkedin' | 'twitter' | 'instagram' | 'facebook' | 'tiktok' | 'youtube' | 'pinterest'
export const NETWORKS: Network[] = ['linkedin', 'twitter', 'instagram', 'facebook', 'tiktok', 'youtube', 'pinterest']
/** Networks the lab can publish to on the current Buffer plan (the others need a paid plan). */
export const PUBLISHABLE: Network[] = ['linkedin', 'twitter', 'instagram', 'facebook']
export type MixKey = 'design' | 'reel' | 'text'
export type Mix = Record<MixKey, number>

export interface BrandKit {
  accent?: string | null
  footer?: string | null
  tag?: string | null
  cta?: string | null
  logo_asset_id?: number | null
}

export interface BrandPlan {
  pillars: string[]
  networks: Network[]
  buffer_channels: Partial<Record<Network, string>>
  postiz_channels?: Partial<Record<Network, string>>
  per_day: number
  mix: Mix
  max_queue: number
  autopilot: boolean
  dry_run: boolean
  blackout: string[]
  facts?: string[]
  tier: 'local' | 'free' | 'paid'
  monthly_budget_usd: number
}

export interface Brand {
  id: number
  name: string
  tone: string
  kit: BrandKit
  plan: Partial<BrandPlan>
}

export interface BrandIn {
  name: string
  tone: string
  kit: BrandKit
  plan: BrandPlan
}

export interface Media {
  url: string
  kind: 'image' | 'video'
  width: number | null
  height: number | null
}

export type ReviewKind = 'content' | 'asset' | 'draft'

export interface ReviewItem {
  key: string
  kind: ReviewKind
  id: string
  brand: string | null
  title: string
  text: string
  network: string | null
  publisher?: 'postiz' | null
  format: 'design' | 'reel' | 'text'
  media: Media | null
  autopilot: boolean
  /** Autopilot editor score (1-10) and its suggested fix; absent when unscored. */
  quality?: { score: number; fix: string; design?: string[] } | null
  created_at: string | null
}

export interface ReviewSource {
  total: number | null
  shown: number
  has_more: boolean
}

export interface ReviewQueue {
  items: ReviewItem[]
  /** Sources whose read failed (posts, images, texts, media): the list is incomplete. */
  errors: string[]
  limit: number
  /** Everything waiting, not only what is listed. */
  total: number
  has_more: boolean
  sources: Record<'posts' | 'images' | 'texts', ReviewSource>
}

export type AutopilotState = 'on' | 'dry_run' | 'off'

export interface HomeBrand {
  id: number
  name: string
  accent: string | null
  state: AutopilotState
  per_day: number
  networks: string[]
  waiting: number
  last_run: { at: string | null; outcome: string; detail: string } | null
}

export interface Activity {
  handed_off?: boolean
  type: 'autopilot' | 'approval' | 'publication'
  at: string | null
  brand: string | null
  outcome: string
  title: string
  detail: string
}

export interface PublicationIssue {
  id: string
  title: string
  reason: string
  state: 'failed' | 'unknown'
  can_retry: boolean
}

export interface HomeData {
  workspace: string | null
  kpis: {
    pipeline: number | null
    waiting: number | null
    scheduled: number | null
    published: number | null
    spend: { minor: number | null; currency: string | null; multi: boolean } | null
  }
  brands: HomeBrand[] | null
  activity: Activity[]
  publication_issues?: PublicationIssue[]
  /** Parts that failed to load: "activity", "last_run". */
  errors: string[]
}

export interface AssetRow {
  id: number
  brand: string
  prompt: string
  file: string
  url: string
  status: 'pending' | 'approved' | 'rejected'
}

export type ContentStatus =
  | 'ideation' | 'producing' | 'review' | 'approved' | 'scheduled' | 'published' | 'archived' | 'handed_off'

export interface ContentRow {
  content_version_id: string
  brand_id: number | null
  title: string
  script: string
  channel: string
  status: ContentStatus
  version: number | null
  asset_ids: number[]
  created_at: string | null
  updated_at: string | null
}

export interface DesignIn {
  brand: string
  template: 'bold' | 'minimal' | 'photo' | 'split'
  size: 'feed' | 'story' | 'square'
  headline: string
  body: string
  cta: string
  photo_asset_id: number | null
}

export interface DesignOut {
  asset_id: number
  file: string
  url: string
  seconds: number
}

export interface AutopilotReport {
  paused?: boolean
  skipped?: string
  brands?: { brand: string; outcome: string; detail: string }[]
}

export interface Learning {
  id: string
  title: string
  body: string
  tags: string[]
  source: string
  created_at: string | null
}
