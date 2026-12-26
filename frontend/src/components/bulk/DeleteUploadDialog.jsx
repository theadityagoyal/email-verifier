import { useEffect, useId, useRef } from 'react'
import { FileSpreadsheet, ShieldCheck, Trash2 } from 'lucide-react'
import { formatDateTimeShortIST } from '@/utils/dateUtils'

export default function DeleteUploadDialog({ fileName, createdAt, onDismiss, onConfirm }) {
  const dialog = useRef(null)
  const id = useId()

  useEffect(() => {
    const element = dialog.current
    element.showModal()
    return () => element.close()
  }, [])

  function dismiss() {
    dialog.current.close()
    onDismiss()
  }

  return (
    <dialog ref={dialog} aria-labelledby={id} aria-describedby={id + '-details'}
      onCancel={onDismiss}
      onClick={event => { if (event.target === event.currentTarget) dismiss() }}
      className="m-auto w-[calc(100%-2rem)] max-w-md max-h-[90dvh] rounded-2xl border bg-[var(--card)] p-0 text-left text-sm text-[var(--foreground)] shadow-2xl backdrop:bg-slate-950/50 backdrop:backdrop-blur-sm">
      <div className="p-5 sm:p-6">
        <header className="flex items-center gap-3">
          <span className="rounded-xl bg-red-500/10 p-3 text-red-700 dark:text-red-400">
            <Trash2 size={21} aria-hidden="true"/>
          </span>
          <div>
            <h2 id={id} className="text-lg font-semibold">Delete upload?</h2>
            <p className="text-[var(--foreground-muted)]">This action cannot be undone.</p>
          </div>
        </header>
        <div id={id + '-details'} className="my-5 space-y-4 leading-6">
          <div className="flex items-center gap-3 rounded-xl border bg-[var(--background)] p-3">
            <FileSpreadsheet size={20} className="shrink-0 text-[var(--primary)]" aria-hidden="true"/>
            <div className="min-w-0">
              <p className="break-words font-semibold">{fileName}</p>
              {createdAt && <p className="text-xs text-[var(--foreground-muted)]">Uploaded {formatDateTimeShortIST(createdAt)} IST</p>}
            </div>
          </div>
          <p>This will permanently delete the original file, saved results, retries, upload notifications and addresses found only in this upload.</p>
          <p className="flex items-start gap-2 text-[var(--foreground-secondary)]">
            <ShieldCheck size={18} aria-hidden="true" className="mt-1 shrink-0 text-emerald-700 dark:text-emerald-400"/>
            Addresses shared with other uploads will be kept.
          </p>
        </div>
        <div className="flex justify-end gap-3 border-t pt-4 font-medium">
          <button type="button" onClick={dismiss} className="rounded-lg border px-4 py-2.5 hover:bg-[var(--muted)]">Cancel</button>
          <button type="button" onClick={() => { dismiss(); onConfirm() }}
            className="flex items-center gap-2 rounded-lg bg-red-700 px-4 py-2.5 text-white hover:bg-red-800">
            <Trash2 size={16} aria-hidden="true"/>Delete upload
          </button>
        </div>
      </div>
    </dialog>
  )
}
