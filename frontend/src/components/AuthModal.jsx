import { useState } from 'react'
import { register, login } from '../api.js'

// Вход / регистрация. onSuccess({token, user}) — наверх; там сохраняем токен и пользователя.
export default function AuthModal({ onClose, onSuccess }) {
  const [mode, setMode] = useState('login')   // 'login' | 'register'
  const [email, setEmail] = useState('')
  const [password, setPassword] = useState('')
  const [err, setErr] = useState(null)
  const [busy, setBusy] = useState(false)

  const submit = async (e) => {
    e.preventDefault()
    setErr(null); setBusy(true)
    try {
      const fn = mode === 'login' ? login : register
      const res = await fn(email.trim(), password)
      onSuccess(res)
    } catch (e2) {
      setErr(String(e2.message || e2))
    } finally {
      setBusy(false)
    }
  }

  return (
    <div className="ov" onClick={(e) => e.target === e.currentTarget && onClose()}>
      <div className="modal authmodal">
        <div className="top">
          <h2>{mode === 'login' ? 'Вход' : 'Регистрация'}</h2>
          <button className="x" onClick={onClose}>×</button>
        </div>
        <form onSubmit={submit} className="authform">
          <label>Email
            <input type="email" value={email} onChange={(e) => setEmail(e.target.value)}
                   placeholder="you@mail.ru" autoFocus required />
          </label>
          <label>Пароль
            <input type="password" value={password} onChange={(e) => setPassword(e.target.value)}
                   placeholder="от 6 символов" minLength={6} required />
          </label>
          {err && <div className="autherr">{err}</div>}
          <button className="btn" type="submit" disabled={busy}>
            {busy ? '…' : mode === 'login' ? 'Войти' : 'Зарегистрироваться'}
          </button>
        </form>
        <div className="authswitch">
          {mode === 'login'
            ? <>Нет аккаунта? <button onClick={() => { setMode('register'); setErr(null) }}>Регистрация</button></>
            : <>Уже есть аккаунт? <button onClick={() => { setMode('login'); setErr(null) }}>Войти</button></>}
        </div>
      </div>
    </div>
  )
}
