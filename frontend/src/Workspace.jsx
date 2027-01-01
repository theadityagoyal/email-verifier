import { createContext, useContext, useEffect, useState } from 'react'
import { Link, Navigate, useLocation } from 'react-router-dom'
import { ArrowRight, Building2, Eye, EyeOff, LockKeyhole, Mail, MailCheck } from 'lucide-react'
import { QueryClientProvider } from '@tanstack/react-query'
import { workspaceQueries } from './services/workspaceQueries'
import { auth, forgetSession } from './services/session'
import { HISTORY_BATCH, normalizeJobsList } from './utils/jobPolling'
import RouteFallback from './components/ui/RouteFallback'
import PasswordRecovery from './components/PasswordRecovery'

const Context = createContext(null)
export const useWorkspace = () => useContext(Context)

export default function Workspace({ children }) {
  const { pathname } = useLocation()
  if (pathname === '/forgot-password' || pathname === '/reset-password') {
    return <PasswordRecovery key={pathname} reset={pathname === '/reset-password'} />
  }
  return <WorkspaceSession>{children}</WorkspaceSession>
}

function SessionQueries({ user, signOut, children }) {
  const [client] = useState(() => workspaceQueries(user.organization_id))
  const { pathname } = useLocation()
  useEffect(() => {
    // Start the primary read before the lazy route finishes mounting.
    if (pathname === '/') {
      client.prefetchQuery({queryKey:['dashboard-stats','overview'], queryFn:async ({signal}) => {
        const {getOverview} = await import('./services/api')
        return getOverview(signal)
      }})
    } else if (pathname === '/bulk') {
      client.prefetchInfiniteQuery({queryKey:['jobs','initial'], initialPageParam:0, queryFn:async ({signal,pageParam}) => {
        const {listJobs} = await import('./services/api')
        return normalizeJobsList(await listJobs({offset:pageParam,size:HISTORY_BATCH}, signal))
      }, staleTime:1000})
    }
  }, [client, pathname])
  useEffect(() => () => client.clear(), [client])
  return (
    <QueryClientProvider client={client}>
      <Context.Provider value={{ user, signOut: () => signOut(client) }}>
        {children}
      </Context.Provider>
    </QueryClientProvider>
  )
}

function WorkspaceSession({ children }) {
  const [user, setUser] = useState(null)
  const [busy, setBusy] = useState(!!sessionStorage.getItem('workspaceToken'))
  const [error, setError] = useState('')
  const [visible, setVisible] = useState(false)
  const location = useLocation()
  const signup = location.pathname === '/signup'
  useEffect(() => {
    setError('')
    setVisible(false)
    if (!user) document.title = signup ? 'Create organization - EmailVerifier' : 'Sign in - EmailVerifier'
  }, [signup, user])

  useEffect(() => {
    if (!sessionStorage.getItem('workspaceToken')) return
    let active = true
    auth('me').then(data => { if (active) setUser(data) })
      .catch(() => { if (active) setError('Could not restore your session. Please sign in again.') })
      .finally(() => { if (active) setBusy(false) })
    return () => { active = false }
  }, [])

  async function login(event) {
    event.preventDefault()
    setBusy(true)
    setError('')
    try {
      const fields = Object.fromEntries(new FormData(event.currentTarget))
      fields.organization = fields.organization.trim().toLowerCase()
      const { token, ...profile } = await auth(signup ? 'signup' : 'login', fields)
      sessionStorage.removeItem('adminToken')
      sessionStorage.setItem('workspaceToken', token)
      setUser(profile)
    } catch (err) {
      setError(err instanceof TypeError || err instanceof SyntaxError ? 'Cannot reach the workspace. Try again.' : err.message)
    } finally {
      setBusy(false)
    }
  }

  async function signOut(client) {
    try { await auth('logout') } catch { /* Clear credentials even if offline. */ }
    client.clear()
    forgetSession()
  }

  if (user) {
    if (signup || location.pathname === '/login') return <Navigate to={location.state?.from || '/'} replace />
    const identity = { ...user, initials: user.organization.slice(0, 2).toUpperCase() }
    return <SessionQueries key={JSON.stringify([user.organization_id, user.email, user.role])}
      user={identity} signOut={signOut}>{children}</SessionQueries>
  }
  if (busy && sessionStorage.getItem('workspaceToken')) return <RouteFallback />
  if (!signup && location.pathname !== '/login') return <Navigate to="/login" state={{ from: location }} replace />

  return (
    <main className="min-h-screen grid place-items-center bg-slate-950 px-5 py-10 text-slate-900"
      style={{ backgroundImage: 'radial-gradient(ellipse at 20% 0%, #312e81, transparent 65%), radial-gradient(ellipse at 100% 90%, #164e63, transparent 55%)' }}>
      <form key={location.pathname} onSubmit={login} className="w-full max-w-md rounded-3xl bg-white p-7 sm:p-10 shadow-2xl">
        <div className="flex items-center gap-2.5 font-bold tracking-tight text-lg">
          <span className="rounded-xl bg-indigo-600 p-2.5 text-white"><MailCheck /></span> EmailVerifier
        </div>
        <h1 className="mt-8 text-2xl font-bold tracking-tight">{signup ? 'Create your organization' : 'Sign in to your workspace'}</h1>
        <p className="mt-2 mb-6 text-sm text-slate-600">{signup ? 'You will be the first administrator. Add team members in Settings after signup.' : 'Enter your organization ID and work email.'}</p>
        {[
          ...(signup ? [['name', 'Organization name', Building2, 'Acme Solutions', 'organization']] : []),
          ['organization', 'Organization ID', Building2, 'acme', 'off'],
          ['email', 'Work email', Mail, 'you@acme.com', 'username'],
          ['password', 'Password', LockKeyhole, signup ? 'At least 12 characters' : 'Enter password', signup ? 'new-password' : 'current-password'],
        ].map(([name, label, Icon, placeholder, autoComplete]) => (
          <div key={name} className="mb-4">
            <label htmlFor={name} className="text-sm font-medium">{label}</label>
            <div className="relative mt-1.5">
              <Icon className="absolute left-3 top-3.5 text-slate-400" size={18} />
              <input id={name} name={name} required autoComplete={autoComplete} placeholder={placeholder}
                maxLength={{ organization: 48, email: 254, name: 100, password: 256 }[name]}
                minLength={signup && name === 'password' ? 12 : 1}
                pattern={name === 'organization' ? '[a-zA-Z][a-zA-Z0-9\\-]{0,47}' : undefined}
                title={name === 'organization' ? 'Start with a letter. Use letters, numbers or hyphens.' : undefined}
                type={name === 'password' && !visible ? 'password' : name === 'email' ? 'email' : 'text'}
                className="w-full rounded-xl border border-slate-300 bg-white px-10 py-3 text-sm text-slate-900 outline-none focus:border-indigo-500 focus:ring-2 focus:ring-indigo-100" />
              {name === 'password' && <button type="button" aria-label={visible ? 'Hide password' : 'Show password'}
                className="absolute right-3 top-3.5 text-slate-500" onClick={() => setVisible(!visible)}>
                {visible ? <EyeOff size={18} /> : <Eye size={18} />}
              </button>}
            </div>
          </div>
        ))}
        {!signup && <Link to="/forgot-password" className="block text-right text-sm font-medium text-indigo-700 hover:underline">Forgot password?</Link>}
        {error && <p role="alert" className="text-sm text-red-700">{error}</p>}
        <button disabled={busy} className="mt-3 w-full flex items-center justify-center gap-2 rounded-xl bg-indigo-600 py-3 font-semibold text-white hover:bg-indigo-700 disabled:opacity-60">
          {busy ? 'Please wait...' : signup ? 'Create organization' : 'Sign in'} <ArrowRight size={18} />
        </button>
        <p className="mt-5 text-center text-sm text-slate-600">
          {signup ? 'Already have an account? ' : 'New organization? '}
          <Link className="font-semibold text-indigo-700" to={signup ? '/login' : '/signup'}>
            {signup ? 'Sign in' : 'Create an organization'}
          </Link>
        </p>
        <a href="/api-guide.html"  className="block mt-6 text-center text-sm font-medium text-indigo-700">API documentation</a>
      </form>
    </main>
  )
}
