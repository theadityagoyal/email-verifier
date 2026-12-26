import { useEffect, useId, useRef, useState } from 'react'
import { Bookmark, ShieldCheck, Trash2 } from 'lucide-react'

// Keep the displayed selection and its action together while live data refreshes.
export function useActionDialog() {
  const [action, setAction] = useState(null)
  return [setAction, action && <ActionDialog {...action} onDismiss={() => setAction(null)} />]
}

export default function ActionDialog({
  title, actionLabel, cancelLabel = 'Cancel', subject, detail, message, kept,
  icon: Icon = Trash2, inputLabel, validate, onConfirm, onDismiss, destructive = !inputLabel,
}) {
  const dialog = useRef(null)
  const input = useRef(null)
  const [error, setError] = useState('')
  const id = useId()
  const ActionIcon = inputLabel ? Bookmark : Icon

  useEffect(() => {
    const element = dialog.current
    element.showModal()
    input.current?.focus()
    return () => element.close()
  }, [])

  function dismiss() {
    dialog.current.close()
    onDismiss()
  }

  function submit(event) {
    event.preventDefault()
    if (!dialog.current.open) return
    const value = input.current?.value.trim()
    if (inputLabel) {
      const problem = value ? validate?.(value) : 'Enter a name for this view.'
      if (problem) {
        setError(problem)
        input.current.focus()
        return
      }
    }
    dismiss()
    onConfirm(value)
  }

  return (
    <dialog ref={dialog} aria-labelledby={id} aria-describedby={id + '-details'}
      onCancel={onDismiss}
      onKeyDown={event => { if (event.key === 'Escape') event.stopPropagation() }}
      onClick={event => { if (event.target === event.currentTarget) dismiss() }}
      className="m-auto w-[calc(100%-2rem)] max-w-md max-h-[90dvh] rounded-2xl border bg-[var(--card)] p-0 text-left text-sm font-normal text-[var(--foreground)] shadow-2xl backdrop:bg-slate-950/50 backdrop:backdrop-blur-sm">
      <form onSubmit={submit} className="p-5 sm:p-6">
        <header className="flex items-center gap-3">
          <span className={'rounded-xl p-3 ' + (!destructive ? 'bg-violet-500/10 text-[var(--primary)]' : 'bg-red-500/10 text-red-700 dark:text-red-400')}>
            <ActionIcon size={21} aria-hidden="true"/>
          </span>
          <h2 id={id} className="text-lg font-semibold">{title}</h2>
        </header>
        <div id={id + '-details'} className="my-5 space-y-4 leading-6">
          {subject && <div className="rounded-xl border bg-[var(--background)] p-3">
            <p className="max-h-28 overflow-y-auto break-words font-semibold">{subject}</p>
            {detail && <p className="mt-1 text-xs text-[var(--foreground-muted)]">{detail}</p>}
          </div>}
          <p>{message}</p>
          {kept && <p className="flex items-start gap-2 text-[var(--foreground-secondary)]">
            <ShieldCheck size={18} aria-hidden="true" className="mt-1 shrink-0 text-emerald-700 dark:text-emerald-400"/>
            {kept}
          </p>}
          {inputLabel && <label className="block font-medium">{inputLabel}
            <input ref={input} className="mt-1 w-full rounded-lg border bg-[var(--background)] px-3 py-2"
              onChange={() => setError('')} aria-invalid={!!error}/>
            {error && <span role="alert" className="block text-error">{error}</span>}
          </label>}
        </div>
        <div className="flex flex-wrap justify-end gap-3 border-t pt-4 font-medium">
          <button type="button" onClick={dismiss} className="rounded-lg border px-4 py-2.5 hover:bg-[var(--muted)]">{cancelLabel}</button>
          <button type="submit" className={'flex items-center gap-2 rounded-lg px-4 py-2.5 text-white ' +
            (!destructive ? 'bg-violet-700 hover:bg-violet-800' : 'bg-red-700 hover:bg-red-800')}>
            <ActionIcon size={16} aria-hidden="true"/>{actionLabel}
          </button>
        </div>
      </form>
    </dialog>
  )
}
