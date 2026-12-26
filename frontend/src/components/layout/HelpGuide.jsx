import { useRef, useState } from 'react'
import { Link, useLocation } from 'react-router-dom'
import { ArrowUpRight, Search } from 'lucide-react'
import { buildGuides, searchGuides } from './helpContent'

const colors = {
  Safe: 'bg-emerald-500', Risky: 'bg-amber-500', Unsafe: 'bg-red-500',
  Unknown: 'bg-slate-400', Processing: 'bg-blue-500',
}

export default function HelpGuide({ admin }) {
  const { pathname } = useLocation()
  const [guides] = useState(() => buildGuides(admin))
  const [topic, setTopic] = useState(() => guides.find(g => g.path === pathname) || guides[0])
  const [query, setQuery] = useState('')
  const results = useRef(null)
  const searching = !!query.trim()
  const displayed = searching ? searchGuides(guides, query) : [topic]

  function select(guide) {
    setQuery('')
    setTopic(guide)
    results.current.scrollTop = 0
  }

  return <div className="flex flex-col min-h-0 flex-1 text-sm">
    <label className="flex items-center gap-2 px-4 mx-4 my-3 border rounded-xl bg-[var(--background)] focus-within:border-[var(--primary)]">
      <Search size={17} className="text-[var(--foreground-muted)]"/>
      <input type="search" aria-label="Search all guides" placeholder="Search all guides, e.g. catch-all or Safe share"
        className="min-w-0 w-full py-3 bg-transparent outline-none" value={query}
        onChange={event => { setQuery(event.target.value); results.current.scrollTop = 0 }}/>
    </label>
    <div className="flex flex-col sm:flex-row flex-1 min-h-0 border-t">
      <nav aria-label="Help topics" className="hidden sm:block w-56 shrink-0 overflow-y-auto p-3 border-r space-y-1">
        {guides.map(guide => <button key={guide.title} onClick={() => select(guide)}
          aria-pressed={!searching && topic === guide}
          className="w-full text-left px-3 py-2 rounded-lg hover:bg-[var(--muted)] aria-pressed:bg-violet-500/10 aria-pressed:font-semibold aria-pressed:text-[var(--primary)]">
          {guide.title}
        </button>)}
      </nav>
      <select aria-label="Help topic" className="sm:hidden m-3 p-2 border rounded-lg bg-[var(--card)]"
        value={searching ? '' : topic.title} onChange={event => select(guides.find(g => g.title === event.target.value))}>
        {searching && <option disabled value="">Search results</option>}
        {guides.map(g => <option key={g.title}>{g.title}</option>)}
      </select>
      <div ref={results} tabIndex={0} role="region" aria-label="Guide articles"
        className="min-w-0 flex-1 overflow-y-auto overscroll-contain bg-[var(--background)] p-4 sm:p-6 space-y-6">
        <div role="status" className={searching ? 'text-[var(--foreground-muted)]' : 'sr-only'}>
          {searching ? displayed.reduce((count,g) => count + g.entries.length, 0) + ' matching articles' : topic.title}
        </div>
        {!displayed.length && <p>Try “Unknown”, “retry” or “export”. <button className="underline" onClick={() => select(topic)}>Clear search</button></p>}
        {displayed.map(guide => <section key={guide.title} className="space-y-3">
          <div className="flex flex-wrap gap-2 items-center justify-between">
            <h3 className="font-bold text-lg">{guide.title}</h3>
            {guide.path && guide.path !== pathname && <Link className="flex items-center gap-1 text-[var(--primary)] hover:underline"
              to={guide.path}>Open page <ArrowUpRight size={15}/></Link>}
          </div>
          {guide.entries.map(([heading, body, example, code]) =>
            <article key={heading} className="rounded-xl bg-[var(--card)] border p-4 leading-6 break-words">
              <h4 className="font-semibold flex items-center gap-2">
                {colors[heading] && <span className={'h-2.5 w-2.5 rounded-full ' + colors[heading]}/>}
                {heading}
              </h4>
              <p className="mt-1 text-[var(--foreground-secondary)]">{body}</p>
              {code && <code className="text-xs text-[var(--foreground-muted)] break-all">{code}</code>}
              {example && <p className="mt-3 border-l-2 border-violet-400 pl-3 whitespace-pre-line">
                <strong className="block text-xs text-[var(--primary)]">Example</strong>{example}
              </p>}
            </article>)}
        </section>)}
      </div>
    </div>
  </div>
}
