import { useEffect, useRef } from 'react'
import { createPortal } from 'react-dom'

// Полноэкранный просмотр фото с листанием. photos — список URL, index — стартовый; onClose/onNav — колбэки.
export default function Lightbox({ photos, index, onClose, onNav }) {
  const closeButton = useRef(null)
  useEffect(() => {
    const previous = document.activeElement
    closeButton.current?.focus()
    return () => previous?.focus()
  }, [])
  useEffect(() => {
    const h = (e) => {
      if (e.key === 'Escape') onClose()
      else if (e.key === 'ArrowLeft') onNav(-1)
      else if (e.key === 'ArrowRight') onNav(1)
    }
    window.addEventListener('keydown', h)
    return () => window.removeEventListener('keydown', h)
  }, [onClose, onNav])

  const many = photos.length > 1
  return createPortal(
    <div className="lb" role="dialog" aria-modal="true" aria-label="Фотографии автомобиля" onClick={(event) => { event.stopPropagation(); if (event.target === event.currentTarget) onClose() }}>
      <button ref={closeButton} className="lb-close" aria-label="Закрыть галерею" onClick={(e) => { e.stopPropagation(); onClose() }}>×</button>
      {many && <button className="lb-nav lb-prev" aria-label="Предыдущее фото" onClick={(e) => { e.stopPropagation(); onNav(-1) }}>‹</button>}
      <img src={photos[index]} alt={`Фото ${index + 1} из ${photos.length}`} onClick={(e) => e.stopPropagation()} />
      {many && <button className="lb-nav lb-next" aria-label="Следующее фото" onClick={(e) => { e.stopPropagation(); onNav(1) }}>›</button>}
      <span className="lb-counter" aria-live="polite">{index + 1} / {photos.length}</span>
    </div>, document.body,
  )
}
