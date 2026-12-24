import { ChevronLeft, ChevronRight } from 'lucide-react';
import { getPageWindow } from '@/utils/pagination';

export default function HistoryPagination({
  page,
  pageSize,
  total,
  onPageChange,
  onPageSizeChange,
  sizeOptions = [10, 20, 50],
}) {
  const pages = Math.max(1, Math.ceil(total / pageSize));

  
  if (total === 0) return null;

  const startItem = (page - 1) * pageSize + 1;
  const endItem = Math.min(page * pageSize, total);

  return (
    <div className="px-4 py-3 flex flex-col sm:flex-row sm:items-center sm:justify-between gap-3">
      <div className="flex items-center gap-3 text-sm text-[var(--foreground-muted)]">
        <span>
          Showing {startItem} to {endItem} of {total} results
        </span>
        <div className="hidden sm:flex items-center gap-2">
          <label htmlFor="bulk-page-size" className="sr-only">Results per page</label>
          <span>Per page:</span>
          <select
            id="bulk-page-size"
            value={pageSize}
            onChange={(e) => onPageSizeChange(Number(e.target.value))}
            className="rounded-lg border border-[var(--muted)] bg-[var(--background)] px-2 py-1 text-sm"
          >
            {sizeOptions.map((o) => (
              <option key={o} value={o}>{o}</option>
            ))}
          </select>
        </div>
      </div>

      <div className="flex items-center gap-1">
        <button
          onClick={() => onPageChange(Math.max(1, page - 1))}
          disabled={page === 1}
          className="h-8 w-8 flex items-center justify-center rounded-lg text-[var(--foreground-muted)] hover:bg-[color:color-mix(in_srgb,var(--muted)_40%,transparent)] disabled:opacity-40 disabled:cursor-not-allowed"
          aria-label="Previous page"
        >
          <ChevronLeft className="h-4 w-4" />
        </button>
        {getPageWindow(page, pages).map((p, i) =>
          p === '...' ? (
            <span key={`e-${i}`} className="px-2 text-sm text-[var(--foreground-muted)]">...</span>
          ) : (
            <button
              key={p}
              onClick={() => onPageChange(p)}
              className={`h-8 w-8 rounded-lg text-sm font-medium ${
                p === page ? 'bg-[var(--primary)] text-white' : 'text-[var(--foreground-secondary)] hover:bg-[color:color-mix(in_srgb,var(--muted)_40%,transparent)]'
              }`}
              aria-current={p === page ? 'page' : undefined}
            >
              {p}
            </button>
          )
        )}
        <button
          onClick={() => onPageChange(Math.min(pages, page + 1))}
          disabled={page >= pages}
          className="h-8 w-8 flex items-center justify-center rounded-lg text-[var(--foreground-muted)] hover:bg-[color:color-mix(in_srgb,var(--muted)_40%,transparent)] disabled:opacity-40 disabled:cursor-not-allowed"
          aria-label="Next page"
        >
          <ChevronRight className="h-4 w-4" />
        </button>
      </div>
    </div>
  );
}
