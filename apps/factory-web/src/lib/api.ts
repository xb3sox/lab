import type {
  AssetRow, AutopilotReport, Brand, BrandIn, ContentRow, DesignIn, DesignOut, HomeData, Learning,
  ReviewItem, ReviewQueue,
} from './types'

/** Field path -> message, from FastAPI/pydantic 422 bodies (e.g. "plan.mix"). */
export type FieldErrors = Record<string, string>

export class ApiError extends Error {
  status: number
  fields: FieldErrors
  constructor(message: string, status: number, fields: FieldErrors = {}) {
    super(message)
    this.status = status
    this.fields = fields
  }
}

type Transport = (input: string, init?: RequestInit) => Promise<Response>
let transport: Transport = (input, init) => fetch(input, init)

/** Mock mode swaps the network for fake data (src/mock); production never calls this. */
export function setTransport(t: Transport) {
  transport = t
}

function cleanMsg(msg: string): string {
  return msg.replace(/^Value error,\s*/i, '').replace(/^Assertion failed,\s*/i, '')
}

/** Turn any error body into one plain sentence plus per-field messages. */
export function parseErrorBody(body: unknown, status: number): ApiError {
  const detail = (body as { detail?: unknown } | null)?.detail
  if (typeof detail === 'string') return new ApiError(cleanMsg(detail), status)
  if (Array.isArray(detail)) {
    const fields: FieldErrors = {}
    for (const d of detail as { loc?: unknown[]; msg?: string }[]) {
      const loc = (d.loc ?? []).filter((x) => x !== 'body').map(String)
      const key = loc.join('.') || '_'
      if (!fields[key]) fields[key] = cleanMsg(String(d.msg ?? 'Invalid value'))
    }
    const first = Object.entries(fields)[0]
    return new ApiError(first ? first[1] : 'Some values are not valid.', status, fields)
  }
  if (status >= 500) return new ApiError('The factory is not answering right now. Try again in a minute.', status)
  return new ApiError('That did not work. Try again.', status)
}

async function request<T>(path: string, init: RequestInit = {}): Promise<T> {
  const headers = new Headers(init.headers)
  headers.set('Accept', 'application/json')
  let res: Response
  try {
    res = await transport(path, { credentials: 'same-origin', ...init, headers })
  } catch {
    throw new ApiError('Cannot reach the factory. Check your connection.', 0)
  }
  if (res.status === 401) {
    const next = window.location.pathname + window.location.search
    window.location.assign('/login?' + new URLSearchParams({ next }).toString())
    throw new ApiError('Your sign-in expired.', 401)
  }
  const text = await res.text()
  let body: unknown
  try {
    body = text ? JSON.parse(text) : null
  } catch {
    body = null
  }
  if (!res.ok) throw parseErrorBody(body, res.status)
  return body as T
}

const json = (data: unknown): RequestInit => ({
  method: 'POST',
  headers: { 'Content-Type': 'application/json' },
  body: JSON.stringify(data),
})

const form = (data: Record<string, string>): RequestInit => ({
  method: 'POST',
  headers: { 'Content-Type': 'application/x-www-form-urlencoded' },
  body: new URLSearchParams(data).toString(),
})

const DECIDE_TIMEOUT_MS = 30_000

export const api = {
  home: () => request<HomeData>('/api/home'),
  automationPause: () => request<{ paused: boolean }>('/api/automation/pause'),
  setAutomationPause: (paused: boolean) =>
    request<{ paused: boolean }>('/api/automation/pause', { ...json({ paused }), method: 'PUT' }),
  resolvePublicationIssue: (id: string, action: 'retry' | 'dismiss') =>
    request<{ status: string }>(`/api/publication-issues/${encodeURIComponent(id)}/${action}`, json({})),
  review: () => request<ReviewQueue>('/api/review'),
  brands: () => request<Brand[]>('/brands'),
  bufferChannels: () => request<{ id: string; service: string; name: string }[]>('/brands/buffer-channels'),
  saveBrand: (b: BrandIn) => request<{ id: number; name: string }>('/brands', json(b)),
  assets: (status: 'pending' | 'approved' | 'rejected') =>
    request<AssetRow[]>('/assets?' + new URLSearchParams({ status }).toString()),
  content: () => request<ContentRow[]>('/creator/content'),
  design: (d: DesignIn) => request<DesignOut>('/creator/design', json(d)),
  learnings: () => request<Learning[]>('/creator/learning'),
  addLearning: (title: string) => request<{ note: Learning }>('/creator/learning', json({ title, source: 'human' })),
  deleteLearning: (id: string) => request<{ deleted: boolean }>(`/creator/learning/${encodeURIComponent(id)}`, { method: 'DELETE' }),
  /** The real render as an object URL (caller revokes it); nothing is saved. */
  designPreview: async (d: DesignIn, signal?: AbortSignal): Promise<string> => {
    let res: Response
    try {
      res = await transport('/creator/design/preview', { credentials: 'same-origin', signal, ...json(d) })
    } catch (e) {
      if ((e as Error).name === 'AbortError') throw e
      throw new ApiError('Cannot reach the factory. Check your connection.', 0)
    }
    if (!res.ok) {
      const body = await res.json().catch(() => null)
      throw parseErrorBody(body, res.status)
    }
    return URL.createObjectURL(await res.blob())
  },
  runAutopilot: () => request<AutopilotReport | null>('/creator/autopilot/run', { method: 'POST' }),
  decide: (item: Pick<ReviewItem, 'kind' | 'id' | 'practice'>, approve: boolean, note = '') => {
    const id = encodeURIComponent(item.id)
    // A decision that hangs is reported as "could not reach the factory" (status 0); the caller then
    // refetches instead of guessing whether the server recorded it.
    const signal = typeof AbortSignal.timeout === 'function' ? AbortSignal.timeout(DECIDE_TIMEOUT_MS) : undefined
    if (item.practice) {
      return request<{ status: string }>(`/creator/practice-feedback/${id}`, { ...json({ liked: approve, reason: note }), signal })
    }
    if (item.kind === 'content') {
      return request<{ status: string }>(`/creator/${approve ? 'approve' : 'reject'}/${id}`, { ...form({ note }), signal })
    }
    const table = item.kind === 'asset' ? 'assets' : 'drafts'
    return request<{ status: string }>(`/${table}/${id}/review`, {
      ...json({ status: approve ? 'approved' : 'rejected', note }),
      signal,
    })
  },
}
