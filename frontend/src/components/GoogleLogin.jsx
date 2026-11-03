import { useEffect, useRef, useState } from 'react'
import { getToken, googleBegin, googleComplete, googleConfig } from '../api.js'
import { loadGoogle } from '../google.js'

export default function GoogleLogin({ onSuccess, onBusy = () => {}, disabled = false, purpose = 'login', password = '' }) {
  const host = useRef(null)
  const callbacks = useRef({ onSuccess, onBusy })
  callbacks.current = { onSuccess, onBusy }
  const [enabled, setEnabled] = useState(false)
  const [ready, setReady] = useState(false)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  const [attempt, setAttempt] = useState(0)
  useEffect(() => {
    const controller = new AbortController()
    const session = getToken()
    let processing = false
    setReady(false); setError('')
    const active = () => !controller.signal.aborted && getToken() === session
    ;(async () => {
      const config = await googleConfig({ signal: controller.signal })
      if (!active() || !config.enabled) return
      setEnabled(true)
      const [google, proof] = await Promise.all([
        loadGoogle(), googleBegin(purpose, password, { signal: controller.signal }),
      ])
      if (!active()) return
      google.initialize({
        client_id: proof.client_id, nonce: proof.nonce, auto_select: false,
        use_fedcm_for_prompt: true, use_fedcm_for_button: true,
        callback: async ({ credential }) => {
          if (!active() || processing || !credential) return
          processing = true; setBusy(true); callbacks.current.onBusy(true)
          try {
            const result = await googleComplete(credential, purpose === 'password' ? password : '', { signal: controller.signal })
            if (active()) callbacks.current.onSuccess(result)
          } catch (e) {
            if (active()) { setError(e.message); setReady(false); host.current?.replaceChildren() }
          } finally {
            if (!controller.signal.aborted) { setBusy(false); callbacks.current.onBusy(false) }
          }
        },
      })
      google.renderButton(host.current, { type: 'standard', theme: 'outline', size: 'large',
        text: purpose === 'login' ? 'signin_with' : 'continue_with', locale: 'ru',
        width: Math.min(360, host.current.clientWidth || 260) })
      setReady(true)
    })().catch(e => { if (active()) setError(e.message) })
    return () => { controller.abort(); host.current?.replaceChildren() }
  }, [purpose, password, attempt])
  return <div className="google-login" hidden={!enabled && !error}>
    <div ref={host} className="google-button" style={{ display: ready && !busy ? 'flex' : 'none' }} inert={disabled ? '' : undefined} />
    {enabled && !ready && !error && <p className="authhint" role="status">Загружаем вход Google…</p>}
    {busy && <p role="status">Подтверждаем вход…</p>}
    {error && <><p className="autherr" role="alert">{error}</p>
      <button className="authlink" type="button" disabled={busy || disabled} onClick={() => setAttempt(n => n + 1)}>Повторить вход Google</button></>}
  </div>
}
