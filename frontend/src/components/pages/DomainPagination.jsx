
import Button from '@/components/ui/Button';
import {
  ChevronLeft,
  ChevronRight,
} from 'lucide-react';
import { getPageWindow } from '@/utils/pagination';

export default function DomainPagination({
  page,
  pages,
  filteredDomainsLength,
  noun = 'domains',
  onPageChange,
  onSizeChange,
  size,
  sizeOptions = [10, 20, 50, 100],
}) {

  return (
    <div className="px-4 py-3 border-t border-[var(--muted)] flex flex-col sm:flex-row sm:items-center sm:justify-between gap-3"
    >
      <div className="flex flex-wrap items-center gap-3 text-sm text-[var(--foreground-muted)]">
        <span>{((page - 1) * size + 1)}–{Math.min(page * size, filteredDomainsLength)} of {filteredDomainsLength.toLocaleString()} {noun}
        </span>
        <div className="flex items-center gap-2">
          <span>Rows per page:</span>
          <select aria-label="Rows per page"
            value={size}
            onChange={(e) => {
              onSizeChange(Number(e.target.value));
            }}
            className="rounded-lg border border-[var(--muted)] bg-[var(--background)] px-2 py-1 text-sm"
          >
            {sizeOptions.map(option => (
              <option key={option} value={option}>
                {option}
              </option>
            ))}
          </select>
        </div>
      </div>
      <div className="flex flex-wrap items-center gap-1">
        <Button aria-label="Previous page" variant="outline" size="sm" onClick={() => onPageChange(Math.max(1, page - 1))} disabled={page === 1}>
          <ChevronLeft className="h-4 w-4" />
        </Button>
        {getPageWindow(page, pages).map((p, i) =>
          p === '...' ? (
            <span key={`ellipsis-${i}`} className="px-2 text-sm text-[var(--foreground-muted)]">
              ...
            </span>
          ) : (
            <button
              key={p}
              onClick={() => onPageChange(p)}
              className={`h-8 w-8 rounded-lg text-sm font-medium ${p === page
                ? 'bg-[var(--primary)] text-white'
                : 'text-[var(--foreground-secondary)] hover:bg-[color:color-mix(in_srgb,var(--muted)_40%,transparent)]'
              }`}
            >
              {p}
            </button>
          )
        )}
        <Button aria-label="Next page" variant="outline" size="sm" onClick={() => onPageChange(Math.min(pages, page + 1))} disabled={page >= pages}>
          <ChevronRight className="h-4 w-4" />
        </Button>
      </div>
    </div>
  );
}