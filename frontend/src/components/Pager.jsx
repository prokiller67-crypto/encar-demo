// Пагинация по общему числу результатов.
export default function Pager({ total, page, pageSize, onPage }) {
  const pages = Math.max(1, Math.ceil((total || 0) / pageSize))
  return (
    <div className="pager">
      <button disabled={page <= 1} onClick={() => onPage(page - 1)}>← назад</button>
      <span className="pg">стр. {page} из {pages}</span>
      <button disabled={page >= pages} onClick={() => onPage(page + 1)}>вперёд →</button>
    </div>
  )
}
