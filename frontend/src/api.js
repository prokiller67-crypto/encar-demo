// Клиент продуктового API. Токен входа держим в localStorage и шлём как Bearer.
const TOKEN_KEY = 'auth_token'
let token = localStorage.getItem(TOKEN_KEY) || null

export const getToken = () => token
export function setToken(t) {
  token = t || null
  if (t) localStorage.setItem(TOKEN_KEY, t)
  else localStorage.removeItem(TOKEN_KEY)
}

async function req(url, opts = {}) {
  const headers = { ...(opts.headers || {}) }
  if (token) headers.Authorization = 'Bearer ' + token
  if (opts.body) headers['Content-Type'] = 'application/json'
  let r
  try { r = await fetch(url, { ...opts, headers }) }
  catch { throw new Error('Нет связи с сервером. Проверьте подключение и повторите действие.') }
  if (!r.ok) {
    let msg = r.status === 429 ? 'Слишком много попыток. Подождите минуту и попробуйте снова.'
      : r.status >= 500 ? 'Сервис временно недоступен. Повторите действие.' : `Ошибка запроса (${r.status})`
    try {
      const detail = (await r.json()).detail
      if (typeof detail === 'string') msg = detail
      else if (Array.isArray(detail)) msg = 'Проверьте заполненные поля: ' + detail.map((x) => x.loc?.at(-1)).join(', ')
    } catch { /* Keep the safe fallback for non-JSON errors. */ }
    const err = new Error(msg); err.status = r.status; throw err
  }
  return r.status === 204 ? null : r.json()
}

// каталог
export const fetchMeta = () => req('/api/meta')
export const fetchCar = (id) => req(`/api/cars/${id}`)
export function fetchCars(params, opts = {}) {
  const p = new URLSearchParams()
  Object.entries(params || {}).forEach(([k, v]) => {
    if (v !== '' && v != null && v !== false) p.set(k, v)
  })
  return req('/api/cars?' + p.toString(), opts)
}

// аккаунты
export const login = (email, password) => req('/api/auth/login', { method: 'POST', body: JSON.stringify({ email, password }) })
export const register = (email, password) => req('/api/auth/register', { method: 'POST', body: JSON.stringify({ email, password }) })
export const fetchMe = () => req('/api/auth/me')
export const googleConfig = (opts = {}) => req('/api/auth/google/config', opts)
export const googleBegin = (purpose, password, opts) => req('/api/auth/google/begin', { ...opts, method: 'POST', body: JSON.stringify({ purpose, password }) })
export const googleComplete = (credential, password, opts) => req('/api/auth/google/complete', { ...opts, method: 'POST', body: JSON.stringify({ credential, password }) })
export const disconnectGoogle = (password) => req('/api/auth/google', { method: 'DELETE', body: JSON.stringify({ password }) })
export const passkeyConfig = () => req('/api/auth/passkeys/config')
export const listPasskeys = () => req('/api/auth/passkeys')
export const passkeyOptions = (purpose, password, opts) => req(`/api/auth/passkeys/${purpose}/options`, { ...opts, method: 'POST', body: JSON.stringify(password == null ? {} : { password }) })
export const passkeyVerify = (purpose, credential, opts) => req(`/api/auth/passkeys/${purpose}/verify`, { ...opts, method: 'POST', body: JSON.stringify({ credential }) })
export const removePasskey = (id, password, opts) => req(`/api/auth/passkeys/${encodeURIComponent(id)}`, { ...opts, method: 'DELETE', body: JSON.stringify({ password }) })

// избранное
export const listFavorites = (opts = {}) => req('/api/favorites', opts)
export const addFavorite = (id) => req(`/api/favorites/${id}`, { method: 'POST' })
export const removeFavorite = (id) => req(`/api/favorites/${id}`, { method: 'DELETE' })

// заметки
export const saveNote = (id, text) => req(`/api/notes/${id}`, { method: 'PUT', body: JSON.stringify({ text }) })

// подборки (сохранённые фильтры) + уведомления
export const listCollections = () => req('/api/collections')
export const createCollection = (name, filters, notify) => req('/api/collections', { method: 'POST', body: JSON.stringify({ name, filters, notify }) })
export const deleteCollection = (id) => req(`/api/collections/${id}`, { method: 'DELETE' })
export const collectionNew = (id) => req(`/api/collections/${id}/new`)
export const markSeen = (id) => req(`/api/collections/${id}/seen`, { method: 'POST' })
