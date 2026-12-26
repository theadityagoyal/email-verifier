import { lazy, Suspense, useRef, useState } from 'react'
import { BookOpen, ExternalLink, X } from 'lucide-react'
import { Link } from 'react-router-dom'

const HelpGuide = lazy(() => import('./HelpGuide'))

export default function HelpMenu({ admin }) {
  const dialog = useRef(null)
  const [open, setOpen] = useState(false)

  return <>
    <button aria-label="Help & documentation" aria-haspopup="dialog" title="Help & documentation"
      className="flex items-center gap-2 rounded-lg p-2 text-sm font-medium hover:bg-[var(--muted)]"
      onClick={() => { setOpen(true); dialog.current.showModal() }}>
      <BookOpen size={20}/><span className="hidden sm:inline">Help</span>
    </button>
    <dialog ref={dialog} aria-labelledby="help-title" onClose={() => setOpen(false)}
      onClick={event => {
        if (event.target === dialog.current || event.target.closest('a')) dialog.current.close()
      }}
      className="m-auto w-full max-w-4xl max-h-none bg-transparent p-0 text-[var(--foreground)] backdrop:bg-slate-950/50 sm:w-[94vw] sm:rounded-2xl">
      <div className="flex flex-col h-[100dvh] sm:h-[min(85dvh,46rem)] bg-[var(--card)]">
        <header className="flex items-center gap-3 px-5 py-3 border-b">
          <BookOpen size={21} className="text-[var(--primary)]"/>
          <h2 id="help-title" className="font-semibold text-lg">Help & documentation</h2>
          <button aria-label="Close help" className="ml-auto rounded-lg hover:bg-[var(--muted)] p-2" onClick={() => dialog.current.close()}><X size={19}/></button>
        </header>
        {open && <Suspense fallback={<p role="status" className="p-5 flex-1">Loading guides…</p>}>
          <HelpGuide admin={admin}/>
        </Suspense>}
        <footer className="flex flex-wrap items-center gap-x-5 gap-y-2 px-5 py-3 text-sm font-medium text-[var(--primary)] border-t">
          <Link to="/emails?status=safe" className="hover:underline">View Safe emails</Link>
          <Link to="/bulk" className="hover:underline">Verify a list</Link>
          <a className="flex items-center gap-1 hover:underline sm:ml-auto" href="/api-guide.html" target="_blank" rel="noreferrer">
            API documentation <ExternalLink size={14}/>
          </a>
        </footer>
      </div>
    </dialog>
  </>
}
