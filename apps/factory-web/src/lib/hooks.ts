import { useCallback, useEffect, useEffectEvent, useState } from 'react'
import { ApiError } from './api'

export interface Resource<T> {
  data: T | undefined
  error: ApiError | null
  loading: boolean
  reload: () => void
  setData: (fn: (prev: T | undefined) => T | undefined) => void
}

interface State<T> {
  data: T | undefined
  error: ApiError | null
  loading: boolean
}

/** Tiny fetch-on-mount hook: no cache library, one request per mount/reload. */
export function useResource<T>(load: () => Promise<T>): Resource<T> {
  const [state, setState] = useState<State<T>>({ data: undefined, error: null, loading: true })
  const [tick, setTick] = useState(0)
  const run = useEffectEvent(() => load())

  useEffect(() => {
    let alive = true
    run()
      .then((data) => alive && setState({ data, error: null, loading: false }))
      .catch((e: unknown) => {
        if (!alive) return
        const error = e instanceof ApiError ? e : new ApiError('Something went wrong.', 0)
        setState((s) => ({ ...s, error, loading: false }))
      })
    return () => {
      alive = false
    }
  }, [tick])

  const reload = useCallback(() => {
    setState((s) => ({ ...s, loading: true }))
    setTick((t) => t + 1)
  }, [])
  const setData = useCallback(
    (fn: (prev: T | undefined) => T | undefined) => setState((s) => ({ ...s, data: fn(s.data) })),
    [],
  )
  return { ...state, reload, setData }
}

/** Document title follows the page. */
export function useTitle(title: string) {
  useEffect(() => {
    document.title = `${title} · Factory`
  }, [title])
}
