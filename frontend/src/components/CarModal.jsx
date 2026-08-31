import { useEffect, useState } from 'react'
import { fetchCar, saveNote } from '../api.js'
import { krw, rub, fmt } from '../format.js'
import Lightbox from './Lightbox.jsx'
import { printCarPdf } from '../pdf.js'

function Spec({ k, v }) {
  if (v == null || v === '') return null
  return <div><span>{k}</span><b>{v}</b></div>
}

// Модалка карточки: сама тянет полную карточку по id. authed → избранное + заметка.
export default function CarModal({ carId, onClose, authed, onToggleFav, onRequireAuth }) {
  const [car, setCar] = useState(null)
  const [err, setErr] = useState(null)
  const [lbIdx, setLbIdx] = useState(null)
  const [fav, setFav] = useState(false)
  const [note, setNote] = useState('')
  const [noteSaved, setNoteSaved] = useState(false)

  useEffect(() => {
    let alive = true
    setCar(null); setErr(null)
    fetchCar(carId).then((c) => {
      if (!alive) return
      setCar(c); setFav(!!c.is_favorite); setNote(c.note || '')
    }).catch((e) => alive && setErr(String(e)))
    return () => { alive = false }
  }, [carId])

  useEffect(() => {
    const h = (e) => { if (e.key === 'Escape' && lbIdx == null) onClose() }
    window.addEventListener('keydown', h)
    return () => window.removeEventListener('keydown', h)
  }, [onClose, lbIdx])

  const photos = car?.photos || []
  const navLb = (d) => setLbIdx((i) => (i + d + photos.length) % photos.length)

  const toggleFav = async () => {
    if (!authed) return onRequireAuth()
    const next = !fav
    setFav(next)
    try { await onToggleFav(carId, fav) } catch { setFav(fav) }
  }
  const doSaveNote = async () => {
    if (!authed) return onRequireAuth()
    await saveNote(carId, note)
    setNoteSaved(true); setTimeout(() => setNoteSaved(false), 1500)
  }

  return (
    <div className="ov" onClick={(e) => e.target === e.currentTarget && onClose()}>
      <div className="modal">
        {!car && !err && <div className="state">Загрузка карточки…</div>}
        {err && <div className="state">Не удалось загрузить: {err}</div>}
        {car && (
          <>
            <div className="top">
              <h2>{car.make} {car.model} · {car.year || ''}</h2>
              <div className="topact">
                <button className={'heart big' + (fav ? ' on' : '')} title="В избранное"
                        onClick={toggleFav}>{fav ? '♥' : '♡'}</button>
                <button className="btn ghost pdf" onClick={() => printCarPdf(car)}>PDF</button>
                <button className="x" onClick={onClose}>×</button>
              </div>
            </div>

            {photos.length > 0 && (
              <div className="gal">
                {photos.slice(0, 12).map((u, i) => (
                  <img key={i} src={u} loading="lazy" onClick={() => setLbIdx(i)} />
                ))}
              </div>
            )}

            <div style={{ padding: '12px 18px 2px' }}>
              <span className="prc">{rub(car.price_rub)}<span className="krw">{krw(car.price_krw)}</span></span>
            </div>

            <div className={'elig ' + (car.eligibility?.eligible ? 'ok' : 'bad')}>
              <b>{car.eligibility?.eligible ? '✓ Допустим к ввозу в РФ' : '✕ Не проходит по таможне'}</b>
              {car.eligibility?.reasons?.length ? <><br />{car.eligibility.reasons.join(' ')}</> : null}
              {car.eligibility?.note ? <><br />{car.eligibility.note}</> : null}
              {car.eligibility?.age != null ? ` · возраст ~${car.eligibility.age} лет` : ''}
            </div>

            <div className="specs">
              <Spec k="Год" v={car.year_month || car.year} />
              <Spec k="Пробег" v={car.mileage != null ? fmt(car.mileage) + ' км' : ''} />
              <Spec k="Топливо" v={car.fuel} />
              <Spec k="Коробка" v={car.transmission} />
              <Spec k="Цвет" v={car.color} />
              <Spec k="Объём, cc" v={car.displacement} />
              <Spec k="Мест" v={car.seat_count} />
              <Spec k="Регион" v={car.region} />
              <Spec k="Тип" v={car.car_type} />
              <Spec k="Просмотры" v={car.view_count} />
            </div>

            {car.description && <div className="desc">{car.description}</div>}

            <div className="notebox">
              <label>Моя заметка</label>
              <textarea value={note} onChange={(e) => setNote(e.target.value)}
                        placeholder={authed ? 'заметка к этому авто…' : 'войдите, чтобы добавлять заметки'}
                        disabled={!authed} rows={2} />
              <button className="btn" onClick={doSaveNote} disabled={!authed}>
                {noteSaved ? 'Сохранено ✓' : 'Сохранить заметку'}
              </button>
            </div>

            <div style={{ padding: '0 18px 18px' }}>
              <a className="src" href={car.url} target="_blank" rel="noreferrer">Первоисточник на encar ↗</a>
            </div>
          </>
        )}
      </div>

      {lbIdx != null && photos.length > 0 && (
        <Lightbox photos={photos} index={lbIdx} onClose={() => setLbIdx(null)} onNav={navLb} />
      )}
    </div>
  )
}
