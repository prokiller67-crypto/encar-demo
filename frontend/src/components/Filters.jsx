import { useState } from 'react'

const EMPTY = {
  q: '', make: '', fuel: '', transmission: '', region: '',
  year_min: '', year_max: '', price_min: '', price_max: '', mileage_max: '',
  eligible_only: false,
}

// Панель фильтров: локальный черновик, применяется по кнопке (а не на каждый ввод — меньше запросов).
export default function Filters({ meta, onApply }) {
  const [d, setD] = useState(EMPTY)
  const set = (k) => (e) =>
    setD({ ...d, [k]: e.target.type === 'checkbox' ? e.target.checked : e.target.value })

  const opts = (arr) =>
    (arr || []).map((o) => <option key={o.value} value={o.value}>{o.label}</option>)

  return (
    <aside className="filters">
      <h3>Фильтры</h3>
      <div className="f">
        <label>Поиск (марка/модель)</label>
        <input value={d.q} onChange={set('q')} placeholder="Tesla, Genesis…"
               onKeyDown={(e) => e.key === 'Enter' && onApply(d)} />
      </div>
      <div className="f">
        <label>Марка</label>
        <select value={d.make} onChange={set('make')}><option value="">любая</option>{opts(meta?.makes)}</select>
      </div>
      <div className="f">
        <label>Топливо</label>
        <select value={d.fuel} onChange={set('fuel')}><option value="">любое</option>{opts(meta?.fuels)}</select>
      </div>
      <div className="f">
        <label>Коробка</label>
        <select value={d.transmission} onChange={set('transmission')}><option value="">любая</option>{opts(meta?.transmissions)}</select>
      </div>
      <div className="f">
        <label>Регион</label>
        <select value={d.region} onChange={set('region')}><option value="">любой</option>{opts(meta?.regions)}</select>
      </div>
      <div className="f">
        <label>Год</label>
        <div className="row2">
          <input type="number" value={d.year_min} onChange={set('year_min')} placeholder="от" />
          <input type="number" value={d.year_max} onChange={set('year_max')} placeholder="до" />
        </div>
      </div>
      <div className="f">
        <label>Цена, ₩</label>
        <div className="row2">
          <input type="number" value={d.price_min} onChange={set('price_min')} placeholder="от" />
          <input type="number" value={d.price_max} onChange={set('price_max')} placeholder="до" />
        </div>
      </div>
      <div className="f">
        <label>Пробег до, км</label>
        <input type="number" value={d.mileage_max} onChange={set('mileage_max')} placeholder="напр. 100000" />
      </div>
      <div className="f">
        <label className="chk">
          <input type="checkbox" checked={d.eligible_only} onChange={set('eligible_only')} />
          только проходные в РФ
        </label>
      </div>
      <button className="btn" onClick={() => onApply(d)}>Применить</button>
      <button className="btn ghost" onClick={() => { setD(EMPTY); onApply(EMPTY) }}>Сбросить</button>
    </aside>
  )
}
