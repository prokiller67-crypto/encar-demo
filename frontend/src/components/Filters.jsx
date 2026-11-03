import { useEffect, useRef, useState } from 'react'

const EMPTY = {
  q: '', make: '', model: '', fuel: '', transmission: '', car_type: '', region: '',
  year_min: '', year_max: '', price_min: '', price_max: '', mileage_max: '',
  eligible_only: false,
}

// Панель фильтров: локальный черновик, применяется по кнопке (а не на каждый ввод — меньше запросов).
export default function Filters({ meta, active, onApply, open, onClose }) {
  const [d, setD] = useState(EMPTY)
  const [error, setError] = useState('')
  const form = useRef(null)
  const closeButton = useRef(null)
  useEffect(() => { setD({ ...EMPTY, ...active }); setError('') }, [active])
  useEffect(() => {
    if (!open) return
    const mobile = window.matchMedia('(max-width: 800px)')
    if (!mobile.matches) { onClose(); return }
    const overflow = document.body.style.overflow
    document.body.style.overflow = 'hidden'
    closeButton.current?.focus()
    const resized = () => { if (!mobile.matches) onClose() }
    const keydown = (event) => {
      if (event.key === 'Escape') { event.preventDefault(); onClose() }
      if (event.key !== 'Tab') return
      const nodes = [...form.current.querySelectorAll('button, input, select')].filter((node) => !node.disabled)
      const first = nodes[0], last = nodes.at(-1)
      if (event.shiftKey && document.activeElement === first) { event.preventDefault(); last?.focus() }
      else if (!event.shiftKey && document.activeElement === last) { event.preventDefault(); first?.focus() }
    }
    mobile.addEventListener('change', resized)
    document.addEventListener('keydown', keydown)
    return () => {
      document.body.style.overflow = overflow
      mobile.removeEventListener('change', resized)
      document.removeEventListener('keydown', keydown)
    }
  }, [open, onClose])
  const set = (k) => (e) =>
    setD({ ...d, [k]: e.target.type === 'checkbox' ? e.target.checked : e.target.value })

  const opts = (arr) =>
    (arr || []).map((o) => <option key={o.value} value={o.value}>{o.label}</option>)

  const apply = (e) => {
    e.preventDefault()
    for (const [key, label] of [['year', 'года'], ['price', 'цены']]) {
      if (d[key + '_min'] !== '' && d[key + '_max'] !== '' && Number(d[key + '_min']) > Number(d[key + '_max'])) {
        setError(`Исправьте диапазон ${label}: нижняя граница больше верхней`)
        return
      }
    }
    setError(''); onApply(d)
  }

  return (
    <>
    {open && <div className="filter-backdrop" onClick={onClose} />}
    <aside id="catalog-filters" className={'filters-panel' + (open ? ' open' : '')}
      role={open ? 'dialog' : undefined} aria-modal={open ? 'true' : undefined} aria-label="Фильтры каталога">
    <form ref={form} className="filters" onSubmit={apply}>
      <div className="filter-heading">
        <h3>Фильтры</h3>
        <button ref={closeButton} className="x filter-close" type="button" aria-label="Закрыть фильтры" onClick={onClose}>×</button>
      </div>
      {['make', 'model'].filter((key) => d[key]).map((key) => <div className="legacy-filter" key={key}>
        <span>{key === 'make' ? meta?.makes?.find((make) => make.value === d.make)?.label || d.make : d.model}</span>
        <button type="button" className="x" aria-label={key === 'make' ? 'Убрать сохранённую марку' : 'Убрать сохранённую модель'} onClick={() => setD({ ...d, [key]: '' })}>×</button>
      </div>)}
      <div className="f">
        <label>Топливо</label>
        <select aria-label="Топливо" value={d.fuel} onChange={set('fuel')}><option value="">любое</option>{opts(meta?.fuels)}</select>
      </div>
      <div className="f">
        <label>Коробка</label>
        <select aria-label="Коробка" value={d.transmission} onChange={set('transmission')}><option value="">любая</option>{opts(meta?.transmissions)}</select>
      </div>
      <div className="f">
        <label>Тип автомобиля</label>
        <select aria-label="Тип автомобиля" value={d.car_type} onChange={set('car_type')}><option value="">любой</option>{opts(meta?.car_types)}</select>
      </div>
      <div className="f">
        <label>Регион</label>
        <select aria-label="Регион" value={d.region} onChange={set('region')}><option value="">любой</option>{opts(meta?.regions)}</select>
      </div>
      <div className="f">
        <label>Год</label>
        <div className="row2">
          <input aria-label="Год от" type="number" min="0" value={d.year_min} onChange={set('year_min')} placeholder="от" />
          <input aria-label="Год до" type="number" min="0" value={d.year_max} onChange={set('year_max')} placeholder="до" />
        </div>
      </div>
      <div className="f">
        <label>Цена, ₩</label>
        <div className="row2">
          <input aria-label="Цена от" type="number" min="0" value={d.price_min} onChange={set('price_min')} placeholder="от" />
          <input aria-label="Цена до" type="number" min="0" value={d.price_max} onChange={set('price_max')} placeholder="до" />
        </div>
      </div>
      <div className="f">
        <label>Пробег до, км</label>
        <input aria-label="Пробег до, км" type="number" min="0" value={d.mileage_max} onChange={set('mileage_max')} placeholder="напр. 100000" />
      </div>
      <div className="f">
        <label className="chk">
          <input type="checkbox" checked={d.eligible_only} onChange={set('eligible_only')} />
          только проходные в РФ
        </label>
      </div>
      {error && <p className="autherr" role="alert">{error}</p>}
      <div className="filter-actions">
        <button className="btn" type="submit">Применить</button>
        <button className="btn ghost" type="button" onClick={() => { setError(''); setD(EMPTY); onApply(EMPTY) }}>Сбросить</button>
      </div>
    </form>
    </aside>
    </>
  )
}
