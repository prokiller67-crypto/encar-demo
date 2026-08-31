import { useEffect, useState } from 'react'
import { listCollections, deleteCollection, collectionNew, markSeen } from '../api.js'

// Сохранённые подборки (=фильтры). Для каждой показываем «новых N» (уведомления), можно применить,
// отметить прочитанными, удалить.
export default function CollectionsPanel({ onApply, onClose }) {
  const [items, setItems] = useState(null)
  const [newCounts, setNewCounts] = useState({})

  const reload = () => listCollections().then((d) => {
    setItems(d.items)
    d.items.forEach((c) =>
      collectionNew(c.id).then((n) => setNewCounts((s) => ({ ...s, [c.id]: n.count }))).catch(() => {}))
  })
  useEffect(() => { reload() }, [])

  const del = async (id) => { await deleteCollection(id); reload() }
  const seen = async (id) => { await markSeen(id); setNewCounts((s) => ({ ...s, [id]: 0 })) }
  const describe = (f) => {
    const parts = []
    if (f.q) parts.push(`«${f.q}»`)
    if (f.make) parts.push(f.make)
    if (f.fuel) parts.push(f.fuel)
    if (f.price_max) parts.push(`до ${Number(f.price_max).toLocaleString('ru-RU')}₩`)
    if (f.year_min) parts.push(`от ${f.year_min}г`)
    if (f.eligible_only) parts.push('проходные')
    return parts.join(' · ') || 'весь инвентарь'
  }

  return (
    <div className="ov" onClick={(e) => e.target === e.currentTarget && onClose()}>
      <div className="modal">
        <div className="top">
          <h2>Мои подборки</h2>
          <button className="x" onClick={onClose}>×</button>
        </div>
        <div className="collist">
          {items == null && <div className="state">Загрузка…</div>}
          {items && items.length === 0 && (
            <div className="state">Пока нет подборок. Настрой фильтры в каталоге и нажми «Сохранить фильтр».</div>
          )}
          {items && items.map((c) => (
            <div className="colrow" key={c.id}>
              <div className="colmain">
                <div className="colname">
                  {c.name}
                  {c.notify && <span className="tag">уведомления</span>}
                  {newCounts[c.id] > 0 && <span className="newbadge">+{newCounts[c.id]} новых</span>}
                </div>
                <div className="colf">{describe(c.filters)}</div>
              </div>
              <div className="colact">
                <button className="btn" onClick={() => { onApply(c.filters); onClose() }}>Открыть</button>
                {newCounts[c.id] > 0 && <button className="btn ghost" onClick={() => seen(c.id)}>прочитано</button>}
                <button className="btn ghost" onClick={() => del(c.id)}>удалить</button>
              </div>
            </div>
          ))}
        </div>
      </div>
    </div>
  )
}
