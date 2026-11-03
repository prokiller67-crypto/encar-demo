import { useEffect, useRef, useState } from 'react'
import { getToken, passkeyConfig } from '../api.js'
import { supportsPasskeys, usePasskey } from '../passkeys.js'

export default function PasskeyLogin({ onSuccess, onBusy, disabled }) {
  const [enabled, setEnabled] = useState(false)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  const controller = useRef(null)
  useEffect(() => {
    let alive = true
    if (supportsPasskeys()) passkeyConfig().then(c => alive && setEnabled(c.enabled)).catch(() => {})
    return () => { alive = false; controller.current?.abort() }
  }, [])
  const login = async () => {
    const current = new AbortController(); controller.current = current
    const session = getToken()
    setBusy(true); onBusy(true); setError('')
    try {
      const result = await usePasskey('login', { signal: current.signal })
      if (!current.signal.aborted && getToken() === session) onSuccess(result)
    } catch (e) { if (!current.signal.aborted) setError(e.message) }
    finally { if (!current.signal.aborted) { setBusy(false); onBusy(false) } }
  }
  if (!enabled) return null
  return <div className="passkey-box">
    <button className="btn" type="button" disabled={busy || disabled} onClick={login}>{busy ? 'Подтвердите на устройстве…' : 'Войти по ключу доступа'}</button>
    <p className="authhint">Face ID, Touch ID или PIN устройства. Если ключ ещё не создан, войдите по паролю.</p>
    {busy && <button className="authlink" type="button" onClick={() => { controller.current?.abort(); setBusy(false); onBusy(false) }}>Отменить</button>}
    {error && <p className="autherr" role="alert">{error}</p>}
  </div>
}
