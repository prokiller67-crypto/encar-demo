import { useState } from 'react'
import { login, register } from '../api.js'
import GoogleLogin from './GoogleLogin.jsx'

export default function AuthModal({ onClose, onSuccess }) {
  const [creating, setCreating] = useState(false)
  const [recovering, setRecovering] = useState(false)
  const [email, setEmail] = useState('')
  const [password, setPassword] = useState('')
  const [confirmation, setConfirmation] = useState('')
  const [err, setErr] = useState(null)
  const [busy, setBusy] = useState(false)

  const submit = async (e) => {
    e.preventDefault()
    if (busy) return
    if (creating && password !== confirmation) {
      setErr('Пароли не совпадают')
      return
    }
    setErr(null); setBusy(true)
    try {
      const res = await (creating ? register : login)(email.trim(), password)
      onSuccess(res)
    } catch (e2) {
      setErr(String(e2.message || e2))
    } finally {
      setBusy(false)
    }
  }

  return (
    <div className="ov" onClick={(e) => e.target === e.currentTarget && onClose()}>
      <div className="modal authmodal" role="dialog" aria-modal="true" aria-label={recovering ? 'Восстановление пароля' : creating ? 'Создать аккаунт' : 'Вход'}>
        <div className="top">
          <h2>{recovering ? 'Восстановление пароля' : creating ? 'Создать аккаунт' : 'Вход'}</h2>
          <button className="x" aria-label="Закрыть вход" onClick={onClose}>×</button>
        </div>
        {recovering ? <div className="authform authrecovery">
          <p>Напишите в Telegram <strong>@prokiller67</strong> и укажите email, с которым зарегистрировались в Encar.</p>
          <p>Поддержка поможет подтвердить, что аккаунт ваш, и восстановить доступ. Пароль отправлять не нужно.</p>
          <a className="btn" href="https://t.me/prokiller67" target="_blank" rel="noopener noreferrer">Написать в Telegram</a>
          <button className="btn ghost" type="button" onClick={() => setRecovering(false)}>Вернуться ко входу</button>
        </div> : <form onSubmit={submit} className="authform">
          <GoogleLogin onSuccess={onSuccess} onBusy={setBusy} disabled={busy} />
          <a className="authhint" href="/privacy.html" target="_blank" rel="noopener noreferrer">Как используются данные аккаунта</a>
          <label>Email
            <input type="email" value={email} onChange={(e) => setEmail(e.target.value)}
                   placeholder="you@mail.ru" name="email" autoComplete="username"
                   autoCapitalize="none" maxLength={254} autoFocus required />
          </label>
          <label>Пароль
            <input type="password" value={password} onChange={(e) => setPassword(e.target.value)}
                   name="password" autoComplete={creating ? 'new-password' : 'current-password'}
                   placeholder={creating ? 'Не менее 8 символов' : 'Ваш пароль'}
                   minLength={creating ? 8 : 6} maxLength={256} required />
          </label>
          {creating && <label>Повторите пароль
            <input type="password" value={confirmation} onChange={(e) => setConfirmation(e.target.value)}
                   name="confirmation" autoComplete="new-password" minLength={8} maxLength={256} required />
          </label>}
          {err && <div className="autherr" role="alert">{err}</div>}
          <button className="btn" type="submit" disabled={busy}>
            {busy ? 'Подождите…' : creating ? 'Создать аккаунт' : 'Войти'}
          </button>
          {!creating && <button className="authlink" type="button" disabled={busy} onClick={() => {
            setRecovering(true); setErr(null); setPassword(''); setConfirmation('')
          }}>Забыли пароль?</button>}
          <button className="btn ghost" type="button" disabled={busy} onClick={() => {
            setCreating(!creating); setErr(null); setPassword(''); setConfirmation('')
          }}>
            {creating ? 'Уже есть аккаунт? Войти' : 'Нет аккаунта? Создать'}
          </button>
        </form>}
      </div>
    </div>
  )
}
