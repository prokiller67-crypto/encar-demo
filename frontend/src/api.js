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
  const r = await fetch(url, { ...opts, headers })
  if (!r.ok) {
    let msg = `HTTP ${r.status}`
    try { msg = (await r.json()).detail || msg } catch { /* нет тела */ }
    const err = new Error(msg); err.status = r.status; throw err
  }
  return r.status === 204 ? null : r.json()
}

// каталог
export const fetchMeta = () => req('/api/meta')
export const fetchCar = (id) => req(`/api/cars/${id}`)
export function fetchCars(params) {
  const p = new URLSearchParams()
  Object.entries(params || {}).forEach(([k, v]) => {
    if (v !== '' && v != null && v !== false) p.set(k, v)
  })
  return req('/api/cars?' + p.toString())
}

// аккаунты
export const register = (email, password) => req('/api/auth/register', { method: 'POST', body: JSON.stringify({ email, password }) })
export const login = (email, password) => req('/api/auth/login', { method: 'POST', body: JSON.stringify({ email, password }) })
export const fetchMe = () => req('/api/auth/me')

// избранное
export const listFavorites = () => req('/api/favorites')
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
