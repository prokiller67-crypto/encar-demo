import { useState } from 'react'
import { createCollection } from '../api.js'

export default function SaveCollectionModal({ filters, onClose, onSaved }) {
  const [name, setName] = useState('Моя подборка')
  const [error, setError] = useState('')
  const [busy, setBusy] = useState(false)
  const submit = async (e) => {
    e.preventDefault()
    if (!name.trim()) { setError('Введите название подборки.'); return }
    setBusy(true); setError('')
    try { await createCollection(name.trim(), filters, true); onSaved() }
    catch (e) { setError(`Не удалось сохранить подборку: ${e.message}`) }
    finally { setBusy(false) }
  }
  return <div className="ov" onClick={(e) => !busy && e.target === e.currentTarget && onClose()}>
    <div className="modal authmodal" role="dialog" aria-label="Сохранить подборку">
      <div className="top"><h2>Сохранить подборку</h2><button className="x" aria-label="Закрыть сохранение подборки" disabled={busy} onClick={onClose}>×</button></div>
      <form className="authform" onSubmit={submit}>
        <label>Название подборки<input value={name} onChange={(e) => setName(e.target.value)} maxLength={100} autoFocus required disabled={busy} /></label>
        {error && <p className="autherr" role="alert">{error}</p>}
        <button className="btn" disabled={busy} type="submit">{busy ? 'Сохраняем…' : 'Сохранить подборку'}</button>
        <button className="btn ghost" disabled={busy} type="button" onClick={onClose}>Отмена</button>
      </form>
    </div>
  </div>
}
