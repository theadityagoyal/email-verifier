import { BookOpen, ExternalLink } from 'lucide-react'
import { Link } from 'react-router-dom'

export default function HelpMenu() {
  return <div className="relative" onKeyDown={e=>{
    if(e.key==='Escape'){
      e.currentTarget.querySelector('details').open=false
      e.currentTarget.querySelector('summary').focus()
    }
  }} onBlur={e=>{
    if(!e.currentTarget.contains(e.relatedTarget)) e.currentTarget.querySelector('details').open=false
  }}>
    <details className="group">
      <summary aria-label="Help & documentation" title="Help & documentation"
        className="list-none rounded-lg p-2 cursor-pointer hover:bg-[var(--muted)] text-[var(--foreground-muted)]">
        <BookOpen size={20}/>
      </summary>
      <div className="absolute -right-24 sm:right-0 z-50 top-full mt-2 w-80 max-w-[90vw] rounded-xl border bg-[var(--card)] shadow-xl text-sm p-4 space-y-3"
        onClick={e=>{if(e.target.closest('a')) e.currentTarget.closest('details').open=false}}>
        <h2 className="font-semibold">Quick guide</h2>
        <Link to="/emails?status=safe" className="block hover:underline">
          <strong>Export Safe emails</strong>
          <span className="block text-xs text-[var(--foreground-muted)]">Choose Safe under Result, then Export matches.</span>
        </Link>
        <Link to="/bulk" className="block hover:underline">
          <strong>Verify a list</strong>
          <span className="block text-xs text-[var(--foreground-muted)]">Upload a spreadsheet with an email column. Open Latest results after retries.</span>
        </Link>
        <p className="text-xs text-[var(--foreground-muted)]">Unknown means the mailbox could not be confirmed. Check the reason before retrying.</p>
        <a className="border-t pt-3 flex items-center justify-between font-medium text-[var(--primary)]" href="/api-guide.html" target="_blank" rel="noreferrer">
          API documentation <ExternalLink size={15}/>
        </a>
      </div>
    </details>
  </div>
}
