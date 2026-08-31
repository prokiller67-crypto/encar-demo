import { useEffect, useState } from 'react'
import { fetchCar } from '../api.js'
import { krw, rub, fmt } from '../format.js'

// Строки сравнения: подпись → как достать значение из карточки.
const ROWS = [
  ['Год', (c) => c.year_month || c.year],
  ['Цена, ₽', (c) => rub(c.price_rub)],
  ['Цена, ₩', (c) => krw(c.price_krw)],
  ['Пробег', (c) => (c.mileage != null ? fmt(c.mileage) + ' км' : '—')],
  ['Топливо', (c) => c.fuel || '—'],
  ['Коробка', (c) => c.transmission || '—'],
  ['Цвет', (c) => c.color || '—'],
  ['Объём, cc', (c) => c.displacement || '—'],
  ['Мест', (c) => c.seat_count || '—'],
  ['Регион', (c) => c.region || '—'],
  ['Тип', (c) => c.car_type || '—'],
  ['Ввоз в РФ', (c) => (c.eligibility?.eligible ? '✓ проходит' : '✕ не проходит')],
]

// Сравнение выбранных авто бок о бок. ids — список id; сами тянем карточки.
export default function CompareModal({ ids, onClose, onRemove }) {
  const [cars, setCars] = useState([])
  const [loading, setLoading] = useState(true)

  useEffect(() => {
    let alive = true
    setLoading(true)
    Promise.all(ids.map((id) => fetchCar(id).catch(() => null)))
      .then((list) => alive && setCars(list.filter(Boolean)))
      .finally(() => alive && setLoading(false))
    return () => { alive = false }
  }, [ids])

  useEffect(() => {
    const h = (e) => e.key === 'Escape' && onClose()
    window.addEventListener('keydown', h)
    return () => window.removeEventListener('keydown', h)
  }, [onClose])

  return (
    <div className="ov" onClick={(e) => e.target === e.currentTarget && onClose()}>
      <div className="modal cmpmodal">
        <div className="top">
          <h2>Сравнение · {cars.length} авто</h2>
          <button className="x" onClick={onClose}>×</button>
        </div>

        {loading ? <div className="state">Загрузка…</div> : (
          <div className="cmpwrap">
            <table className="cmptbl">
              <thead>
                <tr>
                  <th className="rowh"></th>
                  {cars.map((c) => (
                    <th key={c.id}>
                      {c.photo && <div className="cph" style={{ backgroundImage: `url('${c.photo}')` }} />}
                      <div className="cname">{c.make} {c.model}</div>
                      <button className="rm" onClick={() => onRemove(c.id)}>убрать</button>
                    </th>
                  ))}
                </tr>
              </thead>
              <tbody>
                {ROWS.map(([label, get]) => {
                  const vals = cars.map(get)
                  const differ = new Set(vals.map(String)).size > 1
                  return (
                    <tr key={label} className={differ ? 'differ' : ''}>
                      <td className="rowh">{label}</td>
                      {vals.map((v, i) => <td key={i}>{v}</td>)}
                    </tr>
                  )
                })}
              </tbody>
            </table>
          </div>
        )}
      </div>
    </div>
  )
}
