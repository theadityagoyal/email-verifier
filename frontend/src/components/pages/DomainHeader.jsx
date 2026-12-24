import { Download, Trash2 } from 'lucide-react'
import Button from '@/components/ui/Button'

export default function DomainHeader({ selectedLength, onExport, onDeleteSelected, isExporting, isDeleting, disabled, filtered }) {
  return <header className="flex flex-wrap items-center justify-between gap-3">
    <div>
      <h1 className="text-3xl font-bold">Domains</h1>
      <p className="mt-1 text-sm text-[var(--foreground-muted)]">Find delivery issues and review the addresses behind them.</p>
    </div>
    <div className="flex flex-wrap gap-2">
      {selectedLength > 0 && <Button variant="danger" disabled={disabled || isDeleting} onClick={onDeleteSelected}>
        <Trash2 size={16}/> Delete selected ({selectedLength})
      </Button>}
      <Button variant="outline" disabled={disabled || isExporting} onClick={onExport}>
        <Download size={16}/> {isExporting ? 'Exporting...' : filtered ? 'Export matches (CSV)' : 'Export all (CSV)'}
      </Button>
    </div>
  </header>
}
