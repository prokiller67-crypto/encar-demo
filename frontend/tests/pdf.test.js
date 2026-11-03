import assert from 'node:assert/strict'
import { test } from 'node:test'
import { printCarPdf } from '../src/pdf.js'

const car = { make: 'Hyundai', model: 'Test', year: 2021, year_month: '202109', price_krw: 18000000, price_rub: 848880,
  mileage: 42000, fuel: 'Бензин', transmission: 'Автомат', photos: ['https://example.invalid/first.jpg', 'https://example.invalid/second.jpg'],
  description: '<script>alert("unsafe")</script>', url: 'https://fem.encar.com/cars/detail/1001' }

test('blocked popup returns failure for visible UI feedback', () => {
  globalThis.window = { open: () => null }
  assert.equal(printCarPdf(car), false)
})

test('print page contains Cyrillic, prices, only first photo and escaped user content', () => {
  let html = ''
  let closed = false
  globalThis.window = { open: () => ({ document: { write: (value) => { html = value }, close: () => { closed = true } } }) }
  assert.equal(printCarPdf(car), true)
  assert.equal(closed, true)
  for (const text of ['charset="utf-8"', 'Бензин', 'Автомат', '09.2021', car.url, car.photos[0], 'window.print()', 'Сохранить как PDF', 'таможенных платежей']) {
    assert.ok(html.includes(text), text)
  }
  assert.ok(!html.includes(car.photos[1]))
  assert.ok(!html.includes(car.description))
  assert.ok(html.includes('&lt;script&gt;'))
})

test('a car without photos still has a printable page', () => {
  let html = ''
  globalThis.window = { open: () => ({ document: { write: (value) => { html = value }, close() {} } }) }
  assert.equal(printCarPdf({ ...car, photos: [], description: '' }), true)
  assert.ok(html.includes('Hyundai'))
  assert.ok(!html.includes('<img'))
})
