import { krw, rub, fmt } from '../format.js'

function Card({ c, onOpen, onToggleCompare, comparing, onToggleFav }) {
  return (
    <div className="card" onClick={() => onOpen(c.id)}>
      <div className="phwrap">
        {c.photo
          ? <div className="ph" style={{ backgroundImage: `url('${c.photo}')` }} />
          : <div className="ph">нет фото</div>}
        <button
          className={'heart' + (c.is_favorite ? ' on' : '')}
          title={c.is_favorite ? 'В избранном' : 'В избранное'}
          onClick={(e) => { e.stopPropagation(); onToggleFav(c.id, c.is_favorite) }}
        >{c.is_favorite ? '♥' : '♡'}</button>
      </div>
      <div className="body">
        <div className="ttl">{c.make} {c.model}</div>
        <div className="yr">{c.year || '—'} · {fmt(c.mileage)} км</div>
        <div className="prc">{rub(c.price_rub)}<span className="krw">{krw(c.price_krw)}</span></div>
        <div className="meta">
          {c.fuel && <span className="tag">{c.fuel}</span>}
          {c.transmission && <span className="tag">{c.transmission}</span>}
          {c.region && <span className="tag">{c.region}</span>}
        </div>
        {c.eligible
          ? <span className="badge ok">✓ проходит в РФ</span>
          : <span className="badge bad">✕ не проходит</span>}
        <button
          className={'cmp' + (comparing ? ' on' : '')}
          onClick={(e) => { e.stopPropagation(); onToggleCompare(c.id) }}
        >{comparing ? '✓ в сравнении' : '+ сравнить'}</button>
      </div>
    </div>
  )
}

export default function CarGrid({ items, onOpen, onToggleCompare, compareIds, onToggleFav }) {
  if (!items.length) return <div className="state">Ничего не найдено под фильтры.</div>
  return (
    <div className="grid">
      {items.map((c) => (
        <Card key={c.id} c={c} onOpen={onOpen}
              onToggleCompare={onToggleCompare} comparing={compareIds.includes(c.id)}
              onToggleFav={onToggleFav} />
      ))}
    </div>
  )
}
