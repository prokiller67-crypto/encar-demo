// Форматирование чисел/цен/пробега для русскоязычной витрины.
export const fmt = (n) => (n == null ? '—' : Number(n).toLocaleString('ru-RU'))
export const krw = (n) => (n == null ? '—' : fmt(n) + ' ₩')
export const rub = (n) => (n == null ? '—' : fmt(n) + ' ₽')
export const km = (n) => (n == null ? '—' : fmt(n) + ' км')
