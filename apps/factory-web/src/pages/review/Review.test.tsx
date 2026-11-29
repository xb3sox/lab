import { useState, type ComponentProps } from 'react'
import { render, screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import PipelinePage from '../Pipeline'
import { MemoryRouter, Route, Routes } from 'react-router'
import type { ReviewItem, ReviewQueue } from '@/lib/types'
import { ApiError, api } from '@/lib/api'
import { AppShell } from '@/components/layout/AppShell'
import ReviewPage, { ReviewQueueView } from '../Review'
import HomePage from '../Home'
import { filterCounts, indexAfterRemoval, matches, move, restore } from './logic'

const toast = vi.hoisted(() => ({ success: vi.fn(), error: vi.fn() }))
vi.mock('sonner', () => ({ toast }))

const item = (over: Partial<ReviewItem>): ReviewItem => ({
  key: 'asset:1', kind: 'asset', id: '1', brand: 'Acme', title: 'Item', text: 'Body', network: null,
  format: 'design', media: null, autopilot: false, created_at: null, ...over,
})

const ITEMS: ReviewItem[] = [
  item({ key: 'content:a', kind: 'content', id: 'a', title: 'First post', network: 'instagram', media: { url: '/media/a.png', kind: 'image', width: 1080, height: 1350 } }),
  item({ key: 'draft:2', kind: 'draft', id: '2', title: 'Second text', brand: 'Beta', format: 'text' }),
  item({ key: 'asset:3', kind: 'asset', id: '3', title: 'Third image', media: { url: '/media/c.png', kind: 'image', width: 1080, height: 1080 } }),
]

function Harness({ initial = ITEMS, onRefresh, extra = {} }: {
  initial?: ReviewItem[]
  onRefresh?: () => void
  extra?: Partial<ComponentProps<typeof ReviewQueueView>>
}) {
  const [items, setItems] = useState(initial)
  return (
    <MemoryRouter>
      <ReviewQueueView items={items} setItems={(fn) => setItems(fn)} onRefresh={onRefresh} {...extra} />
    </MemoryRouter>
  )
}

const queueOf = (items: ReviewItem[], over: Partial<ReviewQueue> = {}): ReviewQueue => ({
  items, errors: [], limit: 200, total: items.length, has_more: false,
  sources: { posts: { total: 0, shown: 0, has_more: false }, images: { total: 0, shown: 0, has_more: false }, texts: { total: 0, shown: 0, has_more: false } },
  ...over,
})

function App({ at = '/review' }: { at?: string }) {
  return (
    <MemoryRouter initialEntries={[at]}>
      <Routes>
        <Route element={<AppShell />}>
          <Route index element={<HomePage />} />
          <Route path="review" element={<ReviewPage />} />
          <Route path="pipeline" element={<PipelinePage />} />
        </Route>
      </Routes>
    </MemoryRouter>
  )
}

const deferred = <T,>() => {
  let resolve!: (v: T) => void
  const promise = new Promise<T>((res) => { resolve = res })
  return { promise, resolve }
}

const titles = () => screen.queryAllByRole('heading', { level: 2 }).map((h) => h.textContent)

describe('review logic', () => {
  it('filters by kind and brand', () => {
    expect(ITEMS.filter((i) => matches(i, 'design')).map((i) => i.id)).toEqual(['a', '3'])
    expect(ITEMS.filter((i) => matches(i, 'text')).map((i) => i.id)).toEqual(['2'])
    expect(ITEMS.filter((i) => matches(i, 'brand:Beta')).map((i) => i.id)).toEqual(['2'])
    expect(filterCounts(ITEMS)).toMatchObject({ all: 3, design: 2, text: 1, 'brand:Acme': 2, 'brand:Beta': 1 })
  })

  it('moves and clamps the cursor', () => {
    expect(move(0, -1, 3)).toBe(0)
    expect(move(2, 1, 3)).toBe(2)
    expect(move(1, 1, 3)).toBe(2)
    expect(indexAfterRemoval(2, 2)).toBe(1)
    expect(indexAfterRemoval(0, 0)).toBe(0)
  })

  it('restores a failed item at its old place, once', () => {
    const without = [ITEMS[0], ITEMS[2]]
    expect(restore(without, ITEMS[1], 1).map((i) => i.id)).toEqual(['a', '2', '3'])
    expect(restore(ITEMS, ITEMS[1], 1)).toHaveLength(3)
  })
})

describe('ReviewQueueView', () => {
  beforeEach(() => {
    vi.restoreAllMocks()
    toast.success.mockReset()
    toast.error.mockReset()
  })

  it('practice drafts only accept feedback and require a thumbs-down reason', async () => {
    const decide = vi.spyOn(api, 'decide').mockResolvedValue({ status: 'recorded' })
    render(<Harness initial={[{ ...ITEMS[0], practice: true }]} />)
    expect(screen.queryByRole('button', { name: /approve/i })).not.toBeInTheDocument()
    expect(screen.getByRole('button', { name: /thumbs up/i })).toBeEnabled()
    await userEvent.keyboard('a')
    expect(screen.queryByRole('alertdialog')).not.toBeInTheDocument()
    await userEvent.click(screen.getByRole('button', { name: /thumbs down/i }))
    expect(await screen.findByRole('button', { name: 'Save feedback' })).toBeDisabled()
    await userEvent.type(screen.getByLabelText('Why not?'), 'Too formal')
    await userEvent.click(screen.getByRole('button', { name: 'Save feedback' }))
    await waitFor(() => expect(decide).toHaveBeenCalledWith(expect.objectContaining({ practice: true }), false, 'Too formal'))
  })

  it('locks the card while the request is in flight and removes it only after success', async () => {
    const d = deferred<{ status: string }>()
    const decide = vi.spyOn(api, 'decide').mockReturnValue(d.promise)
    render(<Harness />)
    const card = screen.getByRole('article', { name: /first post/i })
    await userEvent.click(within(card).getByRole('button', { name: /approve/i }))
    expect(decide).toHaveBeenCalledWith(expect.objectContaining({ kind: 'content', id: 'a' }), true, '')
    expect(titles()).toContain('First post')
    expect(card).toHaveAttribute('aria-busy', 'true')
    expect(within(card).getByRole('button', { name: /approving/i })).toBeDisabled()
    expect(within(card).getByRole('button', { name: /^reject$/i })).toBeDisabled()
    expect(toast.success).not.toHaveBeenCalled()
    d.resolve({ status: 'approved' })
    await waitFor(() => expect(titles()).not.toContain('First post'))
    expect(toast.success).toHaveBeenCalledWith('Approved “First post”.', expect.anything())
  })

  it('keeps the item when the server refuses', async () => {
    vi.spyOn(api, 'decide').mockRejectedValue(new ApiError('content version is already approved', 422))
    const refresh = vi.fn()
    render(<Harness onRefresh={refresh} />)
    await userEvent.click(within(screen.getByRole('article', { name: /second text/i })).getByRole('button', { name: /approve/i }))
    await waitFor(() => expect(toast.error).toHaveBeenCalled())
    expect(titles()).toEqual(['First post', 'Second text', 'Third image'])
    expect(toast.error).toHaveBeenCalledWith('Could not approve it.', {
      description: 'content version is already approved It is still in the queue.',
    })
    expect(refresh).not.toHaveBeenCalled()
    expect(screen.getByRole('article', { name: /second text/i })).not.toHaveAttribute('aria-busy')
  })

  it('refetches when the outcome is unknown (network failure)', async () => {
    vi.spyOn(api, 'decide').mockRejectedValue(new ApiError('Cannot reach the factory. Check your connection.', 0))
    const refresh = vi.fn()
    render(<Harness onRefresh={refresh} />)
    await userEvent.click(within(screen.getByRole('article', { name: /first post/i })).getByRole('button', { name: /approve/i }))
    await waitFor(() => expect(refresh).toHaveBeenCalledTimes(1))
    expect(toast.error).toHaveBeenCalledWith('Could not confirm — refreshed the list', expect.anything())
    expect(titles()).toContain('First post')
  })

  it('rejects with an optional note from the popover', async () => {
    const decide = vi.spyOn(api, 'decide').mockResolvedValue({ status: 'rejected' })
    render(<Harness />)
    const card = screen.getByRole('article', { name: /third image/i })
    await userEvent.click(within(card).getByRole('button', { name: /^reject$/i }))
    const note = await screen.findByLabelText(/why not/i)
    await userEvent.type(note, 'off brand{Enter}')
    expect(decide).toHaveBeenCalledWith(expect.objectContaining({ kind: 'asset', id: '3' }), false, 'off brand')
    expect(titles()).toEqual(['First post', 'Second text'])
  })

  it('J/K move, A asks before approving (Enter confirms), R opens reject', async () => {
    const decide = vi.spyOn(api, 'decide').mockResolvedValue({ status: 'approved' })
    render(<Harness />)
    expect(screen.getByRole('article', { name: /first post/i })).toHaveAttribute('aria-current', 'true')
    await userEvent.keyboard('j')
    expect(screen.getByRole('article', { name: /second text/i })).toHaveAttribute('aria-current', 'true')
    await userEvent.keyboard('jk')
    expect(screen.getByRole('article', { name: /second text/i })).toHaveAttribute('aria-current', 'true')
    await userEvent.keyboard('a')
    const dialog = await screen.findByRole('alertdialog')
    expect(within(dialog).getByText(/approve this text/i)).toBeInTheDocument()
    expect(decide).not.toHaveBeenCalled()
    await userEvent.keyboard('{Enter}')
    await waitFor(() => expect(decide).toHaveBeenCalledWith(expect.objectContaining({ id: '2' }), true, ''))
    await waitFor(() => expect(screen.getByRole('article', { name: /third image/i })).toHaveAttribute('aria-current', 'true'))
    await userEvent.keyboard('r')
    expect(await screen.findByLabelText(/why not/i)).toHaveFocus()
  })

  it('A then Cancel approves nothing', async () => {
    const decide = vi.spyOn(api, 'decide').mockResolvedValue({ status: 'approved' })
    render(<Harness />)
    await userEvent.keyboard('a')
    await userEvent.click(within(await screen.findByRole('alertdialog')).getByRole('button', { name: /cancel/i }))
    expect(decide).not.toHaveBeenCalled()
    expect(titles()).toHaveLength(3)
  })

  it('says when more is waiting than listed', () => {
    render(<Harness initial={ITEMS} extra={{ total: 450, hasMore: true }} />)
    expect(screen.getByText(/Showing 3 of 450/)).toBeInTheDocument()
  })

  it('never says "All clear" when a source failed to load', () => {
    render(<Harness initial={[]} extra={{ incomplete: true }} />)
    expect(screen.queryByRole('heading', { name: 'All clear' })).not.toBeInTheDocument()
  })

  it('filters by brand with tabs, only when there are 2+ brands', async () => {
    const { unmount } = render(<Harness />)
    await userEvent.click(screen.getByRole('tab', { name: /beta/i }))
    expect(titles()).toEqual(['Second text'])
    await userEvent.click(screen.getByRole('tab', { name: /acme/i }))
    expect(titles()).toEqual(['First post', 'Third image'])
    unmount()
    render(<Harness initial={ITEMS.filter((i) => i.brand === 'Acme')} />)
    expect(screen.queryByRole('tab')).not.toBeInTheDocument()
  })

  it('moves focus to the next card after a decision', async () => {
    vi.spyOn(api, 'decide').mockResolvedValue({ status: 'approved' })
    render(<Harness />)
    const first = screen.getByRole('article', { name: /first post/i })
    await userEvent.click(within(first).getByRole('button', { name: /^approve$/i }))
    await waitFor(() => expect(screen.getByRole('article', { name: /second text/i })).toHaveFocus())
  })

  it('shows a friendly empty state', () => {
    render(<Harness initial={[]} />)
    expect(screen.getByRole('heading', { name: 'All clear' })).toBeInTheDocument()
    expect(screen.getByRole('link', { name: /make a design/i })).toHaveAttribute('href', '/design')
  })
})

describe('review page and shared count', () => {
  beforeEach(() => {
    vi.restoreAllMocks()
    vi.spyOn(api, 'brands').mockResolvedValue([])
  })

  it('shows a retry only for known failures and dismisses uncertain posts', async () => {
    vi.spyOn(api, 'review').mockResolvedValue(queueOf([]))
    const home = vi.spyOn(api, 'home').mockResolvedValue({
      workspace: 'Lab', kpis: { pipeline: 2, waiting: 0, scheduled: 0, published: 0, spend: null },
      brands: [], errors: [], activity: [],
      publication_issues: [
        { id: 'a', state: 'failed', title: 'Queue full', reason: 'Buffer reached its limit.', can_retry: true },
        { id: 'b', state: 'unknown', title: 'Timed out', reason: 'Delivery could not be confirmed.', can_retry: true },
      ],
    })
    const resolve = vi.spyOn(api, 'resolvePublicationIssue').mockResolvedValue({ status: 'dismissed' })
    render(<App at="/" />)
    expect(await screen.findByText('Buffer reached its limit.')).toBeInTheDocument()
    expect(screen.getAllByRole('button', { name: 'Retry once' })).toHaveLength(1)
    home.mockResolvedValue({
      workspace: 'Lab', kpis: { pipeline: 2, waiting: 0, scheduled: 0, published: 0, spend: null },
      brands: [], errors: [], activity: [], publication_issues: [],
    })
    await userEvent.click(screen.getByRole('button', { name: 'Dismiss' }))
    expect(resolve).toHaveBeenCalledWith('b', 'dismiss')
  })

  it('describes a Telegram delivery as a handoff and a confirmed Buffer post as posted', async () => {
    vi.spyOn(api, 'review').mockResolvedValue(queueOf([]))
    vi.spyOn(api, 'home').mockResolvedValue({
      workspace: 'Lab', kpis: { pipeline: 2, waiting: 0, scheduled: 0, published: 1, spend: null },
      brands: [], errors: [],
      activity: [
        { type: 'publication', at: null, brand: null, outcome: 'confirmed', title: 'Media handoff', detail: 'instagram', handed_off: true },
        { type: 'publication', at: null, brand: null, outcome: 'confirmed', title: 'Live post', detail: 'linkedin' },
      ],
    })
    render(<App at="/" />)
    expect(await screen.findByText(/Sent to you to share.*Media handoff/)).toBeInTheDocument()
    expect(screen.getByText(/Posted.*Live post/)).toBeInTheDocument()
    expect(screen.queryByText(/Posted.*Media handoff/)).not.toBeInTheDocument()
  })

  it('counts handoffs and posted content in separate Pipeline columns', async () => {
    vi.spyOn(api, 'review').mockResolvedValue(queueOf([]))
    const row = { brand_id: null, script: '', channel: '', status: 'review' as const,
      version: 1, asset_ids: [], created_at: null, updated_at: null }
    vi.spyOn(api, 'content').mockResolvedValue([
      { ...row, content_version_id: 'handoff', status: 'handed_off', title: 'Media handoff' },
      { ...row, content_version_id: 'posted', status: 'published', title: 'Live post' },
    ])
    render(<App at="/pipeline" />)
    const handoffs = within(await screen.findByRole('region', { name: 'Sent to you to share' }))
    const posted = within(screen.getByRole('region', { name: 'Posted' }))
    expect(handoffs.getByText('Media handoff')).toBeInTheDocument()
    expect(handoffs.getByText('1')).toBeInTheDocument()
    expect(posted.getByText('Live post')).toBeInTheDocument()
    expect(posted.getByText('1')).toBeInTheDocument()
  })

  it('shows a Retry alert for partial data, and the badge and page use one fetch', async () => {
    const review = vi.spyOn(api, 'review').mockResolvedValue(queueOf(ITEMS, { errors: ['images'], total: 3 }))
    render(<App />)
    const alert = await screen.findByText(/could not load images/i)
    expect(alert.closest('[role="alert"]')).toHaveTextContent('Some data could not load')
    expect(review).toHaveBeenCalledTimes(1)
    review.mockResolvedValue(queueOf(ITEMS))
    await userEvent.click(screen.getByRole('button', { name: /retry/i }))
    await waitFor(() => expect(screen.queryByText(/could not load images/i)).not.toBeInTheDocument())
    expect(review).toHaveBeenCalledTimes(2)
  })

  it('badge shows ? with an accessible label when the count fails, and retry fixes it', async () => {
    const review = vi.spyOn(api, 'review').mockRejectedValue(new ApiError('Cannot reach the factory.', 0))
    render(<App />)
    const badges = await screen.findAllByRole('img', { name: 'Review count unavailable' })
    expect(badges[0]).toHaveTextContent('?')
    review.mockResolvedValue(queueOf(ITEMS))
    await userEvent.click(screen.getByRole('button', { name: /retry loading the review count/i }))
    await waitFor(() => expect(screen.queryByRole('img', { name: 'Review count unavailable' })).not.toBeInTheDocument())
    expect(review).toHaveBeenCalledTimes(2)
  })

  it('count follows decisions made on the page', async () => {
    vi.spyOn(api, 'review').mockResolvedValue(queueOf(ITEMS))
    vi.spyOn(api, 'decide').mockResolvedValue({ status: 'approved' })
    render(<App />)
    const nav = (await screen.findAllByRole('navigation', { name: 'Main' }))[0]
    await waitFor(() => expect(within(nav).getByText(/waiting/).parentElement).toHaveTextContent('3'))
    await userEvent.click(within(screen.getByRole('article', { name: /first post/i })).getByRole('button', { name: /approve/i }))
    await waitFor(() => expect(within(nav).getByText(/waiting/).parentElement).toHaveTextContent('2'))
  })

  it('home shows an alert instead of "no activity" when activity failed to load', async () => {
    vi.spyOn(api, 'review').mockResolvedValue(queueOf([]))
    vi.spyOn(api, 'home').mockResolvedValue({
      workspace: 'Lab', brands: [], activity: [], errors: ['activity'],
      kpis: { pipeline: 1, waiting: 0, scheduled: 0, published: 0, spend: null },
    })
    render(<App at="/" />)
    expect(await screen.findByText(/could not load recent activity/i)).toBeInTheDocument()
    expect(screen.queryByText(/nothing has happened yet/i)).not.toBeInTheDocument()
  })
})
