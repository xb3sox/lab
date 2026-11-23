import type { ReviewItem } from '@/lib/types'

export type ReviewFilter = 'all' | 'design' | 'text' | `brand:${string}`

export function matches(item: ReviewItem, filter: ReviewFilter): boolean {
  if (filter === 'all') return true
  if (filter === 'design') return item.format === 'design' || item.format === 'reel' || !!item.media
  if (filter === 'text') return !item.media
  return item.brand === filter.slice('brand:'.length)
}

export function brandsOf(items: ReviewItem[]): string[] {
  return [...new Set(items.map((i) => i.brand).filter((b): b is string => !!b))].sort((a, b) => a.localeCompare(b))
}

export function filterCounts(items: ReviewItem[]): Record<string, number> {
  const out: Record<string, number> = { all: items.length, design: 0, text: 0 }
  for (const i of items) {
    if (matches(i, 'design')) out.design++
    if (matches(i, 'text')) out.text++
    if (i.brand) out[`brand:${i.brand}`] = (out[`brand:${i.brand}`] ?? 0) + 1
  }
  return out
}

/** Index to focus after the item at `index` leaves a list that now has `length` items. */
export function indexAfterRemoval(index: number, length: number): number {
  if (length <= 0) return 0
  return Math.min(index, length - 1)
}

/** J/K movement, clamped. */
export function move(index: number, delta: number, length: number): number {
  if (length <= 0) return 0
  return Math.max(0, Math.min(length - 1, index + delta))
}

/** Put an item back where it was (failed optimistic update). */
export function restore(items: ReviewItem[], item: ReviewItem, at: number): ReviewItem[] {
  if (items.some((i) => i.key === item.key)) return items
  const next = items.slice()
  next.splice(Math.min(at, next.length), 0, item)
  return next
}

/** Width / height for CSS aspect-ratio; null when the size is unknown. */
export function aspect(item: ReviewItem): number | null {
  const w = item.media?.width
  const h = item.media?.height
  return w && h ? w / h : null
}
