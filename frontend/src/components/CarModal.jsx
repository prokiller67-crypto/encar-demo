import { useEffect, useState } from 'react'
import { fetchCar, saveNote } from '../api.js'
import { krw, rub, fmt, yearMonth } from '../format.js'
import Lightbox from './Lightbox.jsx'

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
  const [actionError, setActionError] = useState('')
  const [noteBusy, setNoteBusy] = useState(false)
  const [favBusy, setFavBusy] = useState(false)

  useEffect(() => {
    let alive = true
    setCar(null); setErr(null); setActionError(''); setNoteSaved(false); setLbIdx(null)
    fetchCar(carId).then((c) => {
      if (!alive) return
      setCar(c); setFav(!!c.is_favorite); setNote(c.note || '')
    }).catch((e) => alive && setErr(String(e)))
    return () => { alive = false }
  }, [carId, authed])

  useEffect(() => {
    const h = (e) => { if (e.key === 'Escape' && lbIdx == null) onClose() }
    window.addEventListener('keydown', h)
    return () => window.removeEventListener('keydown', h)
  }, [onClose, lbIdx])

  const photos = car?.photos || []
  const navLb = (d) => setLbIdx((i) => i == null || !photos.length ? null : (i + d + photos.length) % photos.length)

  const toggleFav = async () => {
    if (!authed) return onRequireAuth()
    if (favBusy) return
    setFavBusy(true); setActionError('')
    try {
      const result = await onToggleFav(carId, fav)
      if (result?.ok) setFav(!fav)
      else if (result?.error) setActionError(`Не удалось изменить избранное: ${result.error}`)
    } finally { setFavBusy(false) }
  }
  const doSaveNote = async () => {
    if (!authed) return onRequireAuth()
    if (noteBusy) return
    setNoteBusy(true); setActionError(''); setNoteSaved(false)
    try { await saveNote(carId, note); setNoteSaved(true) }
    catch (e) { setActionError(`Не удалось сохранить заметку: ${e.message}`) }
    finally { setNoteBusy(false) }
  }

  return (
    <div className="ov" onClick={(e) => e.target === e.currentTarget && onClose()}>
      <div className="modal" role="dialog" aria-label="Карточка автомобиля">
        {!car && <button className="x" aria-label="Закрыть карточку" onClick={onClose}>×</button>}
        {!car && !err && <div className="state">Загрузка карточки…</div>}
        {err && <div className="state">Не удалось загрузить: {err}</div>}
        {car && (
          <>
            <div className="top">
              <h2>{car.make} {car.model} · {car.year || ''}</h2>
              <div className="topact">
                <button className={'heart big' + (fav ? ' on' : '')} title="В избранное"
                        disabled={favBusy} onClick={toggleFav}>{fav ? '♥' : '♡'}</button>
                <button className="x" aria-label="Закрыть карточку" onClick={onClose}>×</button>
              </div>
            </div>

            {photos.length > 0 && (
              <div className="gal">
                {photos.slice(0, 12).map((u, i) => (
                  <img key={i} src={u} alt={`Фото автомобиля ${i + 1}`} loading="lazy" onClick={() => setLbIdx(i)} />
                ))}
              </div>
            )}
            {!photos.length && <p className="state">нет фото</p>}

            <div style={{ padding: '12px 18px 2px' }}>
              <span className="prc">{rub(car.price_rub)}<span className="krw">{krw(car.price_krw)}</span></span>
            </div>
            <p className="price-note">Цена в рублях ориентировочная, без доставки и таможенных платежей.</p>

            <div className={'elig ' + (car.eligibility?.eligible ? 'ok' : 'bad')}>
              <b>{car.eligibility?.eligible ? '✓ Допустим к ввозу в РФ' : '✕ Не проходит по таможне'}</b>
              {car.eligibility?.reasons?.length ? <><br />{car.eligibility.reasons.join(' ')}</> : null}
              {car.eligibility?.note ? <><br />{car.eligibility.note}</> : null}
              {car.eligibility?.age != null ? ` · возраст ~${car.eligibility.age} лет` : ''}
            </div>

            <div className="specs">
              <Spec k="Год" v={yearMonth(car.year_month, car.year)} />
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

            {car.description && <div className="desc">
              <p className="price-note">{car.description_translated ? 'Описание продавца · машинный перевод с корейского.' : 'Перевод описания ещё не готов. Пока можно открыть оригинал на корейском.'}</p>
              {car.description_translated && car.description}
              {(car.description_original || !car.description_translated) && <details>
                <summary>Показать оригинал на корейском</summary>
                <div>{car.description_original || car.description}</div>
              </details>}
            </div>}
            {actionError && <p className="autherr notice" role="alert">{actionError}</p>}

            <div className="notebox">
              <label htmlFor="car-note">Моя заметка</label>
              {!authed && <button className="btn ghost" onClick={onRequireAuth}>Войти для заметки</button>}
              <textarea id="car-note" value={note} onChange={(e) => { setNote(e.target.value); setNoteSaved(false) }}
                        placeholder={authed ? 'заметка к этому авто…' : 'войдите, чтобы добавлять заметки'}
                        maxLength={5000} disabled={!authed || noteBusy} rows={2} />
              <button className="btn" onClick={doSaveNote} disabled={!authed || noteBusy}>
                {noteBusy ? 'Сохраняем…' : noteSaved ? 'Сохранено ✓' : 'Сохранить заметку'}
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
