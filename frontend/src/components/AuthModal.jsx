import { useState } from 'react'
import { login } from '../api.js'

// Login only. Accounts are provisioned by the server operator.
export default function AuthModal({ onClose, onSuccess }) {
  const [email, setEmail] = useState('')
  const [password, setPassword] = useState('')
  const [err, setErr] = useState(null)
  const [busy, setBusy] = useState(false)

  const submit = async (e) => {
    e.preventDefault()
    setErr(null); setBusy(true)
    try {
      const res = await login(email.trim(), password)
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
          <h2>Вход</h2>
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
            {busy ? '…' : 'Войти'}
          </button>
        </form>
      </div>
    </div>
  )
}
