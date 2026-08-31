// Плавающая панель снизу: сколько машин выбрано для сравнения + открыть/очистить.
export default function CompareBar({ count, max, onOpen, onClear }) {
  if (!count) return null
  return (
    <div className="cmpbar">
      <span>В сравнении: <b>{count}</b> / {max}</span>
      <button className="btn" onClick={onOpen} disabled={count < 2}>
        Сравнить{count < 2 ? ' (нужно ≥2)' : ` (${count})`}
      </button>
      <button className="btn ghost" onClick={onClear}>Очистить</button>
    </div>
  )
}
