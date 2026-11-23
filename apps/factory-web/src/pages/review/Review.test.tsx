import { useState } from 'react'
import { render, screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { MemoryRouter } from 'react-router'
import type { ReviewItem } from '@/lib/types'
import { ApiError, api } from '@/lib/api'
import { ReviewQueueView } from '../Review'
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

function Harness({ initial = ITEMS }: { initial?: ReviewItem[] }) {
  const [items, setItems] = useState(initial)
  return (
    <MemoryRouter>
      <ReviewQueueView items={items} setItems={(fn) => setItems(fn)} />
    </MemoryRouter>
  )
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

  it('approves optimistically and says so', async () => {
    const decide = vi.spyOn(api, 'decide').mockResolvedValue({ status: 'approved' })
    render(<Harness />)
    const card = screen.getByRole('article', { name: /first post/i })
    await userEvent.click(within(card).getByRole('button', { name: /approve/i }))
    expect(titles()).not.toContain('First post')
    expect(decide).toHaveBeenCalledWith(expect.objectContaining({ kind: 'content', id: 'a' }), true, '')
    await waitFor(() => expect(toast.success).toHaveBeenCalledWith('Approved “First post”.', expect.anything()))
  })

  it('puts the item back when the server refuses', async () => {
    vi.spyOn(api, 'decide').mockRejectedValue(new ApiError('content version is already approved', 422))
    render(<Harness />)
    await userEvent.click(within(screen.getByRole('article', { name: /second text/i })).getByRole('button', { name: /approve/i }))
    await waitFor(() => expect(titles()).toEqual(['First post', 'Second text', 'Third image']))
    expect(toast.error).toHaveBeenCalledWith('Could not approve it.', {
      description: 'content version is already approved It is back in the queue.',
    })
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

  it('J/K move, A approves the focused card, R opens reject', async () => {
    const decide = vi.spyOn(api, 'decide').mockResolvedValue({ status: 'approved' })
    render(<Harness />)
    expect(screen.getByRole('article', { name: /first post/i })).toHaveAttribute('aria-current', 'true')
    await userEvent.keyboard('j')
    expect(screen.getByRole('article', { name: /second text/i })).toHaveAttribute('aria-current', 'true')
    await userEvent.keyboard('jk')
    expect(screen.getByRole('article', { name: /second text/i })).toHaveAttribute('aria-current', 'true')
    await userEvent.keyboard('a')
    expect(decide).toHaveBeenCalledWith(expect.objectContaining({ id: '2' }), true, '')
    expect(screen.getByRole('article', { name: /third image/i })).toHaveAttribute('aria-current', 'true')
    await userEvent.keyboard('r')
    expect(await screen.findByLabelText(/why not/i)).toHaveFocus()
  })

  it('filters with tabs', async () => {
    render(<Harness />)
    await userEvent.click(screen.getByRole('tab', { name: /text/i }))
    expect(titles()).toEqual(['Second text'])
    await userEvent.click(screen.getByRole('tab', { name: /acme/i }))
    expect(titles()).toEqual(['First post', 'Third image'])
  })

  it('shows a friendly empty state', () => {
    render(<Harness initial={[]} />)
    expect(screen.getByRole('heading', { name: 'All clear' })).toBeInTheDocument()
    expect(screen.getByRole('link', { name: /make a design/i })).toHaveAttribute('href', '/design')
  })
})
