import { useEffect, useRef, useState } from 'react'
import { listCollections, deleteCollection, collectionNew, markSeen } from '../api.js'

export default function CollectionsPanel({ meta, onApply, onClose }) {
  const [items, setItems] = useState(null)
  const [counts, setCounts] = useState({})
  const [errors, setErrors] = useState({})
  const [error, setError] = useState('')
  const [busy, setBusy] = useState(null)
  const generation = useRef(0)

  const reload = async () => {
    const run = ++generation.current
    setError(''); setCounts({}); setErrors({})
    try {
      const data = await listCollections()
      if (run !== generation.current) return
      setItems(data.items)
      await Promise.all(data.items.map(async (c) => {
        try {
          const result = await collectionNew(c.id)
          if (run === generation.current) setCounts((s) => ({ ...s, [c.id]: result.count }))
        } catch (e) {
          if (run === generation.current) setErrors((s) => ({ ...s, [c.id]: e.message }))
        }
      }))
    } catch (e) { if (run === generation.current) setError(e.message) }
  }
  useEffect(() => { reload(); return () => { generation.current++ } }, [])

  const action = async (id, remove) => {
    if (busy != null) return
    setBusy(id); setError('')
    try {
      if (remove) { await deleteCollection(id); await reload() }
      else {
        await markSeen(id)
        const result = await collectionNew(id)
        setCounts((s) => ({ ...s, [id]: result.count }))
        setErrors((s) => ({ ...s, [id]: null }))
      }
    } catch (e) { setError(`Не удалось ${remove ? 'удалить подборку' : 'отметить прочитанным'}: ${e.message}`) }
    finally { setBusy(null) }
  }
  const describe = (f) => {
    const label = (options, value) => options?.find((o) => o.value === value)?.label || value
    const parts = []
    if (f.q) parts.push(`«${f.q}»`)
    if (f.make) parts.push(label(meta?.makes, f.make))
    if (f.fuel) parts.push(label(meta?.fuels, f.fuel))
    if (f.price_max != null) parts.push(`до ${Number(f.price_max).toLocaleString('ru-RU')}₩`)
    if (f.year_min != null) parts.push(`от ${f.year_min}г`)
    return parts.join(' · ') || 'Фильтры подборки — в каталоге по кнопке «Открыть»'
  }

  return (
    <div className="ov" onClick={(e) => e.target === e.currentTarget && onClose()}>
      <div className="modal" role="dialog" aria-label="Мои подборки">
        <div className="top"><h2>Мои подборки</h2><button className="x" aria-label="Закрыть подборки" onClick={onClose}>×</button></div>
        <div className="collist">
          {error && <p className="autherr" role="alert">{error}</p>}
          {(error || Object.values(errors).some(Boolean)) && <button className="btn ghost" onClick={reload}>Повторить проверку подборок</button>}
          {items == null && !error && <div className="state">Загрузка…</div>}
          {items?.length === 0 && <div className="state">Пока нет подборок. Настрой фильтры в каталоге и нажми «Сохранить фильтр».</div>}
          {items?.map((c) => (
            <div className="colrow" key={c.id}>
              <div className="colmain">
                <div className="colname">{c.name}{counts[c.id] > 0 && <span className="newbadge">+{counts[c.id]} новых</span>}</div>
                <div className="colf">{describe(c.filters)}</div>
                {errors[c.id] && <p className="autherr" role="alert">Не удалось проверить новые объявления: {errors[c.id]}</p>}
                {counts[c.id] == null && !errors[c.id] && <small>Проверяем новые объявления…</small>}
              </div>
              <div className="colact">
                <button className="btn" onClick={() => { onApply(c.filters); onClose() }}>Открыть</button>
                {counts[c.id] > 0 && <button className="btn ghost" disabled={busy != null} onClick={() => action(c.id, false)}>прочитано</button>}
                <button className="btn ghost" disabled={busy != null} onClick={() => action(c.id, true)}>удалить</button>
              </div>
            </div>
          ))}
        </div>
      </div>
    </div>
  )
}
