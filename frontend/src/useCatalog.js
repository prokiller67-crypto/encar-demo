import { useCallback, useEffect, useRef, useState } from 'react'
import { fetchCars, listFavorites } from './api.js'

const PAGE_SIZE = 24

export default function useCatalog({ filters, sort, view, user, retry }) {
  const [data, setData] = useState({ total: 0, items: [] })
  const [loading, setLoading] = useState(true)
  const [error, setError] = useState(null)
  const [hasMore, setHasMore] = useState(false)
  const current = useRef(null)

  useEffect(() => {
    const controller = new AbortController()
    const run = { alive: true, busy: false, page: 0, done: false }
    current.current = run
    setData({ total: 0, items: [] }); setHasMore(false); setError(null)

    run.load = async () => {
      if (!run.alive || run.busy || run.done) return
      run.busy = true
      setLoading(true); setError(null)
      const page = run.page + 1
      try {
        const response = view === 'favorites'
          ? await listFavorites({ signal: controller.signal })
          : await fetchCars({ ...filters, sort, page, page_size: PAGE_SIZE }, { signal: controller.signal })
        if (!run.alive) return
        run.page = page
        run.done = view === 'favorites' || response.items.length === 0 || page * PAGE_SIZE >= response.total
        setData((previous) => {
          const items = page === 1 ? response.items : [...previous.items, ...response.items]
          return { total: response.total, items: [...new Map(items.map((car) => [car.id, car])).values()] }
        })
        setHasMore(!run.done)
      } catch (failure) {
        if (run.alive) setError(String(failure.message || failure))
      } finally {
        run.busy = false
        if (run.alive) setLoading(false)
      }
    }
    run.load()
    return () => { run.alive = false; controller.abort() }
  }, [filters, sort, view, user, retry])

  const loadMore = useCallback(() => current.current?.load(), [])
  return { data, setData, loading, error, hasMore, loadMore }
}
