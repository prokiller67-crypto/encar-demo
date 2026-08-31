import { useEffect } from 'react'

// Полноэкранный просмотр фото с листанием. photos — список URL, index — стартовый; onClose/onNav — колбэки.
export default function Lightbox({ photos, index, onClose, onNav }) {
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
  return (
    <div className="lb" onClick={onClose}>
      <span className="cls" onClick={(e) => { e.stopPropagation(); onClose() }}>×</span>
      {many && <div className="nav prev" onClick={(e) => { e.stopPropagation(); onNav(-1) }}>‹</div>}
      <img src={photos[index]} alt="" onClick={(e) => e.stopPropagation()} />
      {many && <div className="nav next" onClick={(e) => { e.stopPropagation(); onNav(1) }}>›</div>}
    </div>
  )
}
