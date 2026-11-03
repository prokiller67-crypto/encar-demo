// Экспорт карточки авто в PDF без внешних библиотек: открываем чистую печатную страницу в новом
// окне и вызываем печать (пользователь сохраняет как PDF). Заявка, п.7.
import { krw, rub, fmt, yearMonth } from './format.js'

const esc = (s) => String(s ?? '').replace(/[&<>"]/g, (c) =>
  ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;' }[c]))

export function printCarPdf(car) {
  const rows = [
    ['Год', yearMonth(car.year_month, car.year)],
    ['Цена', `${rub(car.price_rub)}  (${krw(car.price_krw)})`],
    ['Пробег', car.mileage != null ? fmt(car.mileage) + ' км' : '—'],
    ['Топливо', car.fuel], ['Коробка', car.transmission], ['Цвет', car.color],
    ['Объём, cc', car.displacement], ['Мест', car.seat_count],
    ['Регион', car.region], ['Тип', car.car_type],
    ['Ввоз в РФ', car.eligibility?.eligible ? '✓ проходит' : '✕ не проходит'],
  ].filter(([, v]) => v != null && v !== '')

  const photo = (car.photos || [])[0]
  const html = `<!doctype html><html lang="ru"><head><meta charset="utf-8">
    <title>${esc(car.make)} ${esc(car.model)} ${esc(car.year || '')}</title>
    <style>
      body{font-family:-apple-system,Segoe UI,Roboto,sans-serif;color:#111;margin:32px;font-size:13px}
      h1{font-size:20px;margin:0 0 4px} .price{font-size:18px;font-weight:700;margin:8px 0 16px}
      img{max-width:100%;max-height:320px;border-radius:8px;margin-bottom:16px}
      table{border-collapse:collapse;width:100%} td{padding:6px 10px;border-bottom:1px solid #eee}
      td.k{color:#666;width:180px} .elig{margin:12px 0;padding:10px 12px;border-radius:8px;
        background:${car.eligibility?.eligible ? '#e8f7ee' : '#fdeaea'}}
      .desc{margin-top:14px;color:#333;white-space:pre-wrap;line-height:1.5;overflow-wrap:anywhere}
      tr,img{break-inside:avoid} a{overflow-wrap:anywhere}
      @media print{.print-button{display:none} body{margin:12mm}}
      a{color:#2563eb} .foot{margin-top:20px;color:#888;font-size:11px}
    </style></head><body>
    <h1>${esc(car.make)} ${esc(car.model)} · ${esc(car.year || '')}</h1>
    <button class="print-button" onclick="window.print()">Печать / Сохранить как PDF</button>
    <div class="price">${rub(car.price_rub)} <span style="color:#888;font-weight:400">(${krw(car.price_krw)})</span></div>
    <p>Цена в рублях ориентировочная, без доставки и таможенных платежей.</p>
    ${photo ? `<img src="${esc(photo)}">` : ''}
    <div class="elig"><b>${car.eligibility?.eligible ? '✓ Допустим к ввозу в РФ' : '✕ Не проходит по таможне'}</b>
      ${car.eligibility?.note ? '<br>' + esc(car.eligibility.note) : ''}</div>
    <table>${rows.map(([k, v]) => `<tr><td class="k">${esc(k)}</td><td>${esc(v)}</td></tr>`).join('')}</table>
    ${car.description ? `<p>${car.description_translated ? 'Машинный перевод с корейского.' : 'Описание продавца в оригинале.'}</p><div class="desc">${esc(car.description)}</div>` : ''}
    <div class="foot">Источник: <a href="${esc(car.url)}">${esc(car.url)}</a> · Корейский авторынок — каталог</div>
    <script>window.onload=()=>{window.print()}</script>
    </body></html>`

  const w = window.open('', '_blank')
  if (!w) return false
  w.document.write(html)
  w.document.close()
  return true
}
