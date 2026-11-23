import { createContext, useCallback, useContext, useMemo, type ReactNode } from 'react'
import { api, type ApiError } from './api'
import { useResource } from './hooks'
import type { ReviewItem, ReviewQueue } from './types'

export type CountStatus = 'loading' | 'ok' | 'error'

interface ReviewState {
  queue: ReviewQueue | undefined
  error: ApiError | null
  /** Items waiting in total (not just the ones listed); null until known. */
  count: number | null
  status: CountStatus
  loading: boolean
  /** Refetch the queue; the sidebar badge and the Review page both follow it. */
  refresh: () => void
  /** Apply a local change to the listed items; the total moves with them. */
  setItems: (fn: (prev: ReviewItem[]) => ReviewItem[]) => void
}

const Ctx = createContext<ReviewState>({
  queue: undefined,
  error: null,
  count: null,
  status: 'loading',
  loading: false,
  refresh: () => {},
  setItems: () => {},
})

/** The single source for the review queue: one fetch feeds the sidebar badge and the Review page. */
export function ReviewProvider({ children }: { children: ReactNode }) {
  const res = useResource(api.review)
  const { setData, reload } = res

  const setItems = useCallback(
    (fn: (prev: ReviewItem[]) => ReviewItem[]) =>
      setData((prev) => {
        if (!prev) return prev
        const items = fn(prev.items)
        return { ...prev, items, total: Math.max(0, prev.total + items.length - prev.items.length) }
      }),
    [setData],
  )

  const value = useMemo<ReviewState>(
    () => ({
      queue: res.data,
      error: res.error,
      count: res.data ? res.data.total : null,
      status: res.error ? 'error' : res.data ? 'ok' : 'loading',
      loading: res.loading,
      refresh: reload,
      setItems,
    }),
    [res.data, res.error, res.loading, reload, setItems],
  )
  return <Ctx.Provider value={value}>{children}</Ctx.Provider>
}

export const useReviewQueue = () => useContext(Ctx)
