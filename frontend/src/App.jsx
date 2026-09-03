import { useEffect, useState } from 'react'
import {
  fetchMeta, fetchCars, fetchMe, setToken, getToken,
  listFavorites, addFavorite, removeFavorite, createCollection,
} from './api.js'
import { fmt } from './format.js'
import Filters from './components/Filters.jsx'
import CarGrid from './components/CarGrid.jsx'
import Pager from './components/Pager.jsx'
import CarModal from './components/CarModal.jsx'
import CompareBar from './components/CompareBar.jsx'
import CompareModal from './components/CompareModal.jsx'
import AuthModal from './components/AuthModal.jsx'
import CollectionsPanel from './components/CollectionsPanel.jsx'

const PAGE_SIZE = 24
const MAX_COMPARE = 4
const SORTS = [
  ['fresh', 'Сначала свежие'], ['price_asc', 'Цена ↑'], ['price_desc', 'Цена ↓'],
  ['year_desc', 'Год ↓'], ['year_asc', 'Год ↑'], ['mileage_asc', 'Пробег ↑'], ['mileage_desc', 'Пробег ↓'],
]

export default function App() {
  const [meta, setMeta] = useState(null)
  const [filters, setFilters] = useState({})
  const [sort, setSort] = useState('fresh')
  const [page, setPage] = useState(1)
  const [data, setData] = useState({ total: 0, items: [] })
  const [loading, setLoading] = useState(true)
  const [error, setError] = useState(null)
  const [selectedId, setSelectedId] = useState(null)
  const [compareIds, setCompareIds] = useState([])
  const [showCompare, setShowCompare] = useState(false)
  const [user, setUser] = useState(null)
  const [authOpen, setAuthOpen] = useState(false)
  const [collectionsOpen, setCollectionsOpen] = useState(false)
  const [view, setView] = useState('catalog')   // 'catalog' | 'favorites'
  const hasActiveFilters = Object.values(filters).some((value) => value !== '' && value !== false && value != null)

  useEffect(() => { fetchMeta().then(setMeta).catch((e) => setError(String(e))) }, [])
  useEffect(() => {
    if (getToken()) fetchMe().then(setUser).catch(() => setToken(null))
  }, [])

  useEffect(() => {
    let alive = true
    setLoading(true); setError(null)
    const p = view === 'favorites'
      ? listFavorites()
      : fetchCars({ ...filters, sort, page, page_size: PAGE_SIZE })
    p.then((r) => alive && setData({ total: r.total, items: r.items }))
      .catch((e) => alive && setError(String(e.message || e)))
      .finally(() => alive && setLoading(false))
    return () => { alive = false }
  }, [filters, sort, page, view, user])

  const apply = (f) => { setFilters(f); setPage(1); setView('catalog') }

  const onAuthSuccess = ({ token, user }) => {
    setToken(token); setUser(user); setAuthOpen(false)
  }
  const logout = () => { setToken(null); setUser(null); setView('catalog') }

  const toggleFavorite = async (id, currently) => {
    if (!user) { setAuthOpen(true); return }
    if (currently) await removeFavorite(id); else await addFavorite(id)
    setData((d) => {
      let items = d.items.map((c) => (c.id === id ? { ...c, is_favorite: !currently } : c))
      let total = d.total
      if (view === 'favorites' && currently) { items = items.filter((c) => c.id !== id); total -= 1 }
      return { total, items }
    })
  }

  const saveFilter = async () => {
    if (!user) { setAuthOpen(true); return }
    const name = window.prompt('Название подборки:', 'Моя подборка')
    if (!name) return
    await createCollection(name.trim(), filters, true)
    window.alert('Подборка сохранена. Новые объявления под этот фильтр — в разделе «Подборки».')
  }

  // компоненты сравнения
  const toggleCompare = (id) => setCompareIds((cur) =>
    cur.includes(id) ? cur.filter((x) => x !== id)
      : cur.length >= MAX_COMPARE ? cur : [...cur, id])
  const removeCompare = (id) => setCompareIds((cur) => {
    const next = cur.filter((x) => x !== id)
    if (next.length < 2) setShowCompare(false)
    return next
  })

  return (
    <>
      <header className="hdr">
        <h1>Корейский авторынок</h1>
        <span className="sub">каталог инвентаря encar · на русском · с отметкой ввоза в РФ</span>
        <nav className="hdrnav">
          <button className={'nav' + (view === 'catalog' ? ' on' : '')} onClick={() => setView('catalog')}>Каталог</button>
          {user && <button className={'nav' + (view === 'favorites' ? ' on' : '')} onClick={() => setView('favorites')}>Избранное</button>}
          {user && <button className="nav" onClick={() => setCollectionsOpen(true)}>Подборки</button>}
          {user
            ? <><span className="uemail">{user.email}</span><button className="nav" onClick={logout}>Выйти</button></>
            : <button className="nav prim" onClick={() => setAuthOpen(true)}>Войти</button>}
        </nav>
        <span className="fx">{meta?.fx ? `₩→₽ ${meta.fx.rate.toFixed(4)}` : 'курс…'}</span>
      </header>

      <div className="layout">
        {view === 'catalog' && <Filters meta={meta} onApply={apply} />}

        <main>
          <div className="bar">
            <span className="cnt">
              {loading ? 'загрузка…'
                : error ? `ошибка: ${error}`
                : view === 'favorites' ? `в избранном: ${fmt(data.total)}`
                : `найдено: ${fmt(data.total)}`}
            </span>
            {view === 'catalog' && (
              <>
                <button className="savef" onClick={saveFilter}>★ Сохранить фильтр</button>
                <select value={sort} onChange={(e) => { setSort(e.target.value); setPage(1) }}>
                  {SORTS.map(([v, l]) => <option key={v} value={v}>{l}</option>)}
                </select>
              </>
            )}
          </div>

          {!error && !loading && (
            <CarGrid items={data.items} onOpen={setSelectedId}
                     onToggleCompare={toggleCompare} compareIds={compareIds}
                     onToggleFav={toggleFavorite}
                     emptyText={view === 'favorites'
                       ? 'В избранном пока нет автомобилей.'
                       : hasActiveFilters
                         ? 'Ничего не найдено под выбранные фильтры.'
                         : 'Каталог готов. Объявления появятся после загрузки данных.'} />
          )}
          {!error && view === 'catalog' && data.total > 0 && (
            <Pager total={data.total} page={page} pageSize={PAGE_SIZE} onPage={setPage} />
          )}
        </main>
      </div>

      {selectedId != null && (
        <CarModal carId={selectedId} onClose={() => setSelectedId(null)}
                  authed={!!user} onToggleFav={toggleFavorite}
                  onRequireAuth={() => setAuthOpen(true)} />
      )}

      <CompareBar count={compareIds.length} max={MAX_COMPARE}
                  onOpen={() => setShowCompare(true)} onClear={() => setCompareIds([])} />
      {showCompare && compareIds.length >= 2 && (
        <CompareModal ids={compareIds} onClose={() => setShowCompare(false)} onRemove={removeCompare} />
      )}

      {authOpen && <AuthModal onClose={() => setAuthOpen(false)} onSuccess={onAuthSuccess} />}
      {collectionsOpen && <CollectionsPanel onClose={() => setCollectionsOpen(false)} onApply={apply} />}
    </>
  )
}
