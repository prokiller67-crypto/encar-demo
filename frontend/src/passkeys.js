import { passkeyOptions, passkeyVerify } from './api.js'

export const supportsPasskeys = () => !!(window.isSecureContext && window.PublicKeyCredential && navigator.credentials?.create && navigator.credentials?.get)
const decode = (s) => Uint8Array.from(atob(s.replace(/-/g, '+').replace(/_/g, '/')), c => c.charCodeAt(0))
const encode = (buffer) => btoa(String.fromCharCode(...new Uint8Array(buffer))).replace(/\+/g, '-').replace(/\//g, '_').replace(/=+$/, '')

function serialize(credential) {
  const response = { clientDataJSON: encode(credential.response.clientDataJSON) }
  for (const key of ['attestationObject', 'authenticatorData', 'signature', 'userHandle']) {
    if (credential.response[key]) response[key] = encode(credential.response[key])
  }
  if (credential.response.getTransports) response.transports = credential.response.getTransports()
  return { id: credential.id, rawId: encode(credential.rawId), type: credential.type, response,
    clientExtensionResults: credential.getClientExtensionResults() }
}

export async function usePasskey(purpose, { password, signal } = {}) {
  if (!supportsPasskeys()) throw new Error('Этот браузер не поддерживает ключи доступа. Войдите по паролю.')
  try {
    const options = await passkeyOptions(purpose, password, { signal })
    options.challenge = decode(options.challenge)
    for (const field of ['excludeCredentials', 'allowCredentials']) {
      if (options[field]) options[field] = options[field].map(c => ({ ...c, id: decode(c.id) }))
    }
    if (options.user) options.user.id = decode(options.user.id)
    const credential = purpose === 'register'
      ? await navigator.credentials.create({ publicKey: options, signal })
      : await navigator.credentials.get({ publicKey: options, signal })
    if (!credential || signal?.aborted) throw new DOMException('Cancelled', 'AbortError')
    return await passkeyVerify(purpose, serialize(credential), { signal })
  } catch (error) {
    if (['NotAllowedError', 'AbortError'].includes(error.name)) throw new Error('Действие не подтверждено. Попробуйте ещё раз или войдите по паролю.')
    if (error.name === 'InvalidStateError') throw new Error('На этом устройстве ключ уже сохранён. Используйте его для входа.')
    if (error.name === 'SecurityError') throw new Error('Откройте Encar по его HTTPS-адресу в обычном браузере.')
    throw error
  }
}
