import { useCallback, useEffect, useRef, useState } from 'react'
import {
  fetchMeta, fetchMe, setToken, getToken, addFavorite, removeFavorite,
} from './api.js'
import { fmt, refreshDate } from './format.js'
import Filters from './components/Filters.jsx'
import CarGrid from './components/CarGrid.jsx'
import useCatalog from './useCatalog.js'
import { initialTheme, applyTheme } from './theme.js'
import CarModal from './components/CarModal.jsx'
import CompareBar from './components/CompareBar.jsx'
import CompareModal from './components/CompareModal.jsx'
import AuthModal from './components/AuthModal.jsx'
import AccountModal from './components/AccountModal.jsx'
import CollectionsPanel from './components/CollectionsPanel.jsx'
import SaveCollectionModal from './components/SaveCollectionModal.jsx'

const MAX_COMPARE = 4
const SORTS = [
  ['fresh', 'Сначала свежие'], ['price_asc', 'Цена ↑'], ['price_desc', 'Цена ↓'],
  ['year_desc', 'Год ↓'], ['year_asc', 'Год ↑'], ['mileage_asc', 'Пробег ↑'], ['mileage_desc', 'Пробег ↓'],
]

export default function App() {
  const [meta, setMeta] = useState(null)
  const [filters, setFilters] = useState({})
  const [sort, setSort] = useState('fresh')
  const [metaError, setMetaError] = useState(null)
  const [message, setMessage] = useState(null)
  const [retry, setRetry] = useState(0)
  const favoriteBusy = useRef(new Set())
  const [selectedId, setSelectedId] = useState(null)
  const [compareIds, setCompareIds] = useState([])
  const [showCompare, setShowCompare] = useState(false)
  const [user, setUser] = useState(null)
  const [authOpen, setAuthOpen] = useState(false)
  const [accountOpen, setAccountOpen] = useState(false)
  const [collectionsOpen, setCollectionsOpen] = useState(false)
  const [saveCollectionOpen, setSaveCollectionOpen] = useState(false)
  const [view, setView] = useState('catalog')   // 'catalog' | 'favorites'
  const [theme, setTheme] = useState(initialTheme)
  const [filtersOpen, setFiltersOpen] = useState(false)
  const [query, setQuery] = useState('')
  const moreRef = useRef(null)
  const headerRef = useRef(null)
  const filterButton = useRef(null)
  const { data, setData, loading, error, hasMore, loadMore } = useCatalog({ filters, sort, view, user, retry })
  const hasActiveFilters = Object.values(filters).some((value) => value !== '' && value !== false && value != null)
  const filterCount = Object.entries(filters).filter(([key, value]) => key !== 'q' && value !== '' && value !== false && value != null).length

  useEffect(() => applyTheme(theme), [theme])
  useEffect(() => {
    const header = headerRef.current
    const measure = () => document.documentElement.style.setProperty('--header-height', `${header.offsetHeight}px`)
    measure()
    const observer = new ResizeObserver(measure)
    observer.observe(header)
    return () => observer.disconnect()
  }, [])
  useEffect(() => setQuery(filters.q || ''), [filters.q])
  useEffect(() => {
    const target = moreRef.current
    if (!target || loading || error || !hasMore || view !== 'catalog' || !window.IntersectionObserver) return
    const observer = new IntersectionObserver((entries) => {
      if (entries.some((entry) => entry.isIntersecting)) loadMore()
    }, { rootMargin: '400px' })
    observer.observe(target)
    return () => observer.disconnect()
  }, [loading, error, hasMore, view, loadMore, data.items.length])

  useEffect(() => {
    let alive = true
    const load = () => fetchMeta().then((m) => { if (alive) { setMeta(m); setMetaError(null) } })
      .catch((e) => alive && setMetaError(e.message))
    load()
    const timer = setInterval(load, 60000)
    return () => { alive = false; clearInterval(timer) }
  }, [retry])
  useEffect(() => {
    if (getToken()) fetchMe().then(setUser).catch(() => setToken(null))
  }, [])

  const closeFilters = useCallback(() => { setFiltersOpen(false); filterButton.current?.focus() }, [])
  const apply = (f) => { setFilters(f); setView('catalog'); closeFilters() }

  const onAuthSuccess = ({ token, user }) => {
    setToken(token); setUser(user); setAuthOpen(false)
  }
  const logout = () => {
    setAccountOpen(false)
    setToken(null); setUser(null); setView('catalog'); setSelectedId(null); setCollectionsOpen(false); setSaveCollectionOpen(false); setMessage(null)
  }

  const toggleFavorite = async (id, currently) => {
    if (!user) { setAuthOpen(true); return { ok: false } }
    if (favoriteBusy.current.has(id)) return { ok: false }
    const session = getToken()
    favoriteBusy.current.add(id)
    try {
      if (currently) await removeFavorite(id); else await addFavorite(id)
      if (getToken() !== session) return { ok: false }
      setData((d) => {
        let items = d.items.map((c) => (c.id === id ? { ...c, is_favorite: !currently } : c))
        let total = d.total
        if (view === 'favorites' && currently) { items = items.filter((c) => c.id !== id); total -= 1 }
        return { total, items }
      })
      setMessage(null)
      return { ok: true }
    } catch (e) {
      setMessage({ error: true, text: `Не удалось изменить избранное: ${e.message}` })
      return { ok: false, error: e.message }
    } finally { favoriteBusy.current.delete(id) }
  }

  const saveFilter = () => {
    if (!user) { setAuthOpen(true); return }
    setSaveCollectionOpen(true)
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
      <header className="hdr" ref={headerRef}>
        <h1>Корейский авторынок</h1>
        <span className="sub">каталог инвентаря encar · на русском · с отметкой ввоза в РФ</span>
        <nav className="hdrnav">
          <button className={'nav' + (view === 'catalog' ? ' on' : '')} onClick={() => setView('catalog')}>Каталог</button>
          {user && <button className={'nav' + (view === 'favorites' ? ' on' : '')} onClick={() => setView('favorites')}>Избранное</button>}
          {user && <button className="nav" onClick={() => setCollectionsOpen(true)}>Подборки</button>}
          {view === 'catalog' && <button ref={filterButton} className="nav filter-toggle" aria-expanded={filtersOpen}
            aria-controls="catalog-filters" onClick={() => setFiltersOpen(true)}>Фильтры{filterCount ? ` (${filterCount})` : ''}</button>}
          <button className="nav theme-toggle" onClick={() => setTheme(theme === 'dark' ? 'light' : 'dark')}
            aria-label={theme === 'dark' ? 'Включить светлую тему' : 'Включить тёмную тему'}>
            {theme === 'dark' ? '☀ Светлая тема' : '☾ Тёмная тема'}</button>
          {user
            ? <><button className="nav uemail" aria-label="Аккаунт" onClick={() => setAccountOpen(true)}>{user.email}</button><button className="nav" onClick={logout}>Выйти</button></>
            : <button className="nav prim" onClick={() => setAuthOpen(true)}>Войти</button>}
        </nav>
        <span className="fx">{meta?.fx ? `₩→₽ ${meta.fx.rate.toFixed(4)}` : 'курс…'}</span>
      </header>

      <div className="catalog-info">
        <p><a href="/privacy.html" target="_blank" rel="noopener noreferrer">Конфиденциальность</a></p>
        <p>Учебная выборка Encar · {meta ? fmt(meta.bounds.total) : '…'} объявлений. Поиск работает по нашей базе.</p>
        <p>Последнее успешное обновление выборки: <b>{meta ? refreshDate(meta.refresh?.last_success) : 'проверяем…'}</b>
          {meta?.refresh && !['ok', 'never'].includes(meta.refresh.status) && ' · Последняя попытка не завершена успешно; доступны ранее сохранённые данные.'}</p>
        <p>Цена в рублях ориентировочная, без доставки и таможенных платежей. {meta?.fx && `Курс: ${meta.fx.date}; ${meta.fx.source}.`}</p>
        {metaError && <p role="alert">Не удалось проверить состояние каталога: {metaError}</p>}
        <details className="help"><summary>Как пользоваться сервисом</summary>
          <p>Введите марку или модель на русском или латиницей и нажмите «Найти». Дополнительные параметры доступны в «Фильтрах». «Сбросить» возвращает весь каталог. При прокрутке автомобили подгружаются автоматически.</p>
          <p>Нажмите на автомобиль для просмотра характеристик. Фотографии открываются в галерее; стрелки листают, Esc закрывает. Первоисточник открывается в новой вкладке.</p>
          <p>Нажмите «Войти», затем «Нет аккаунта? Создать», чтобы зарегистрироваться. После входа сердце сохраняет автомобиль в избранном. В карточке можно сохранить личную заметку; пустой текст удаляет её.</p>
          <p>«Сохранить фильтр» создаёт именованную подборку. В «Подборках» показаны новые поступления с момента последней отметки «прочитано». Изменение цены уже знакомой машины не считается новым объявлением.</p>
          <p>Добавьте от двух до четырёх машин через «+ сравнить». Различия выделены в таблице.</p>
          <p>При ошибке повторите действие. Перед покупкой проверьте цену и наличие на Encar; отметка ввоза — предварительная оценка по имеющимся полям.</p>
        </details>
      </div>

      <div className="layout">
        {view === 'catalog' && <Filters meta={meta} active={filters} onApply={apply} open={filtersOpen} onClose={closeFilters} />}

        <main>
          {view === 'catalog' && <form className="search-form" onSubmit={(event) => {
            event.preventDefault(); apply({ ...filters, make: '', model: '', q: query.trim() })
          }}>
            <label htmlFor="catalog-search">Марка или модель</label>
            <div className="search-row">
              <input id="catalog-search" type="search" value={query} onChange={(event) => setQuery(event.target.value)} placeholder="Киа, Кайен, BMW…" />
              <button className="btn" type="submit">Найти</button>
            </div>
          </form>}
          {message && <div className={message.error ? 'autherr notice' : 'notice'} role={message.error ? 'alert' : 'status'}>{message.text}</div>}
          <div className="bar">
            <span className="cnt">
              {loading && !data.items.length ? 'загрузка…'
                : view === 'favorites' ? `в избранном: ${fmt(data.total)}`
                : `найдено: ${fmt(data.total)}`}
            </span>
            {view === 'catalog' && (
              <>
                <button className="savef" onClick={saveFilter}>★ Сохранить фильтр</button>
                <select aria-label="Сортировка" value={sort} onChange={(e) => setSort(e.target.value)}>
                  {SORTS.map(([v, l]) => <option key={v} value={v}>{l}</option>)}
                </select>
              </>
            )}
          </div>
          {metaError && <button className="savef" onClick={() => setRetry((r) => r + 1)}>Повторить проверку каталога</button>}

          {(data.items.length > 0 || (!error && !loading)) && (
            <CarGrid items={data.items} onOpen={setSelectedId}
                     onToggleCompare={toggleCompare} compareIds={compareIds}
                     onToggleFav={toggleFavorite}
                     emptyText={view === 'favorites'
                       ? 'В избранном пока нет автомобилей.'
                       : hasActiveFilters
                         ? 'Ничего не найдено под выбранные фильтры.'
                         : 'Каталог готов. Объявления появятся после загрузки данных.'} />
          )}
          {error && <div className="load-error" role="alert"><p>{error}</p>
            <button className="btn ghost" onClick={loadMore}>Повторить загрузку</button></div>}
          {view === 'catalog' && <div className="load-more" ref={moreRef}>
            <p role="status">{loading ? 'Загружаем автомобили…' : data.items.length > 0
              ? `Показано ${fmt(data.items.length)} из ${fmt(data.total)}${hasMore ? '' : ' · Вы просмотрели все результаты'}` : ''}</p>
            {hasMore && !error && <button className="btn ghost" disabled={loading} onClick={loadMore}>Показать ещё</button>}
          </div>}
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
      {accountOpen && user && <AccountModal user={user} onClose={() => setAccountOpen(false)} onSuccess={({ token, user: updated }) => {
        if (token) setToken(token)
        setUser(updated)
      }} />}
      {collectionsOpen && <CollectionsPanel meta={meta} onClose={() => setCollectionsOpen(false)} onApply={apply} />}
      {saveCollectionOpen && <SaveCollectionModal filters={filters} onClose={() => setSaveCollectionOpen(false)}
        onSaved={() => { setSaveCollectionOpen(false); setMessage({ text: 'Подборка сохранена. Новые объявления — в разделе «Подборки».' }) }} />}
    </>
  )
}
