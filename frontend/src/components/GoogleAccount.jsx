import { useEffect, useState } from 'react'
import { disconnectGoogle, googleConfig } from '../api.js'
import GoogleLogin from './GoogleLogin.jsx'

export default function GoogleAccount({ user, onSuccess }) {
  const [enabled, setEnabled] = useState(false)
  const [password, setPassword] = useState('')
  const [confirmation, setConfirmation] = useState('')
  const [pending, setPending] = useState(null)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  const [message, setMessage] = useState('')
  useEffect(() => {
    let alive = true
    googleConfig().then(c => alive && setEnabled(c.enabled)).catch(() => {})
    return () => { alive = false }
  }, [])
  const success = result => {
    setPending(null); setPassword(''); setConfirmation(''); setBusy(false)
    setMessage(result.user.has_password && !user.has_password ? 'Запасной пароль сохранён.' : 'Google подключён. Ваши данные сохранены.')
    onSuccess(result)
  }
  const prepare = e => {
    e.preventDefault(); setError(''); setMessage('')
    if (!password || (!user.has_password && (password.length < 8 || password !== confirmation))) {
      setError(user.has_password ? 'Введите текущий пароль.' : 'Введите пароль от 8 символов и повторите его.'); return
    }
    setPending({ purpose: user.has_password ? 'link' : 'password', password })
  }
  const disconnect = async () => {
    setBusy(true); setError(''); setMessage('')
    try {
      const result = await disconnectGoogle(password)
      onSuccess(result); setPassword(''); setMessage('Google отключён. Остальные сеансы завершены. Входите по паролю.')
    } catch (e) { setError(e.message) }
    finally { setBusy(false) }
  }
  if (!enabled) return null
  return <section className="authform google-account" aria-label="Вход через Google">
    <h3>Вход через Google</h3>
    {user.google_connected ? <p className="authhint">Подключён: {user.google_email}</p>
      : <p className="authhint">Подключите Google к этому аккаунту — избранное, заметки и подборки сохранятся.</p>}
    {!user.has_password && <p className="authhint">Вы входите через Google. Здесь можно создать запасной пароль; для сохранения подтвердите тот же Google-аккаунт.</p>}
    {pending ? <>
      <GoogleLogin {...pending} onSuccess={success} onBusy={setBusy} />
      <button className="authlink" type="button" disabled={busy} onClick={() => { setPending(null); setPassword(''); setConfirmation('') }}>Отменить</button>
    </> : <form onSubmit={prepare}>
      <label>{user.has_password ? 'Текущий пароль Encar' : 'Новый запасной пароль'}
        <input type="password" value={password} onChange={e => setPassword(e.target.value)} disabled={busy}
          autoComplete={user.has_password ? 'current-password' : 'new-password'} minLength={user.has_password ? 1 : 8} maxLength={256} required />
      </label>
      {!user.has_password && <label>Повторите запасной пароль<input type="password" value={confirmation} onChange={e => setConfirmation(e.target.value)}
        autoComplete="new-password" minLength={8} maxLength={256} disabled={busy} required /></label>}
      {user.has_password && user.google_connected
        ? <button className="btn ghost" type="button" disabled={busy || !password} onClick={disconnect}>Отключить Google</button>
        : <button className="btn" type="submit" disabled={busy}>{user.has_password ? 'Подключить Google' : 'Создать запасной пароль'}</button>}
    </form>}
    {message && <p role="status">{message}</p>}
    {error && <p className="autherr" role="alert">{error}</p>}
  </section>
}
