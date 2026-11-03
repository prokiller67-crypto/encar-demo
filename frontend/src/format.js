// Форматирование чисел/цен/пробега для русскоязычной витрины.
export const fmt = (n) => (n == null ? '—' : Number(n).toLocaleString('ru-RU'))
export const krw = (n) => (n == null ? '—' : fmt(n) + ' ₩')
export const rub = (n) => (n == null ? '—' : fmt(n) + ' ₽')
export const km = (n) => (n == null ? '—' : fmt(n) + ' км')
export const yearMonth = (value, year) => {
  const text = String(value || '')
  return /^\d{4}(0[1-9]|1[0-2])$/.test(text) ? `${text.slice(4)}.${text.slice(0, 4)}` : year || value || '—'
}
export const refreshDate = (value) => {
  if (!value) return 'ещё не выполнялось'
  // Legacy runs have no timezone: do not silently reinterpret their timestamps.
  if (!value.includes('T')) return value
  const date = new Date(value)
  return Number.isNaN(date.getTime()) ? value : date.toLocaleString('ru-RU')
}
