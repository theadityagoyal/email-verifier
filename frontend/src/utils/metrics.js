export function percent(count, total) {
  if (!Number.isFinite(count) || !Number.isFinite(total) || total <= 0) return null
  return (count * 100 / total).toFixed(1) + '%'
}
