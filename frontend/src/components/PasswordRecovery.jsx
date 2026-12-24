import { useEffect, useState } from 'react'
import { Link, useLocation } from 'react-router-dom'
import { MailCheck } from 'lucide-react'
import { auth } from '@/services/session'

export default function PasswordRecovery({ reset }) {
  const { hash } = useLocation()
  const token = hash.slice(1)
  const invalid = reset && !/^[A-Za-z0-9_-]{43}$/.test(token)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  const [done, setDone] = useState(false)
  const title = done ? (reset ? 'Password updated' : 'Check your inbox')
    : invalid ? 'Invalid reset link' : reset ? 'Set a new password' : 'Forgot password?'
  useEffect(() => { document.title = title + ' - EmailVerifier' }, [title])

  async function submit(event) {
    event.preventDefault()
    const data = Object.fromEntries(new FormData(event.currentTarget))
    if (reset && data.password !== data.confirm) {
      setError('Passwords do not match.')
      return
    }
    setError('')
    setBusy(true)
    try {
      if (reset) {
        await auth('reset-password', { token, password: data.password })
        sessionStorage.removeItem('workspaceToken')
        window.history.replaceState(window.history.state, '', '/reset-password')
      } else {
        await auth('forgot-password', { ...data, organization: data.organization.trim().toLowerCase() })
      }
      setDone(true)
    } catch (err) {
      setError(err.message)
    } finally {
      setBusy(false)
    }
  }

  const fields = reset
    ? [['password', 'New password', 'password'], ['confirm', 'Confirm new password', 'password']]
    : [['organization', 'Organization ID', 'text'], ['email', 'Work email', 'email']]
  return (
    <main className="min-h-screen grid place-items-center bg-gradient-to-br from-indigo-950 via-slate-950 to-cyan-950 px-5 py-10 text-slate-900">
      <section className="w-full max-w-md rounded-3xl bg-white p-7 sm:p-10 shadow-2xl">
        <div className="flex items-center gap-2.5 font-bold text-lg">
          <span className="rounded-xl bg-indigo-600 p-2.5 text-white"><MailCheck /></span> EmailVerifier
        </div>
        <h1 className="mt-8 mb-2 text-2xl font-bold tracking-tight">{title}</h1>
        {done ? <p role="status" className="text-sm text-slate-600">
          {reset ? 'Sign in again with your new password.'
            : 'If the account exists, you will receive a reset link. Use the latest email within 15 minutes. Check your spam folder too.'}
        </p> : !invalid && <form onSubmit={submit} className="space-y-4">
          <p className="text-sm text-slate-600">{reset ? 'Use at least 12 characters.' : 'Enter your organization ID and work email to request a reset link.'}</p>
          {fields.map(([name, label, type]) => <label key={name} className="block text-sm font-medium">
            {label}
            <input type={type} name={name} required minLength={reset ? 12 : 1}
              maxLength={reset ? 256 : name === 'email' ? 254 : 48}
              autoComplete={reset ? 'new-password' : name === 'email' ? 'username' : 'off'}
              className="mt-1.5 w-full rounded-xl border border-slate-300 bg-white p-3 outline-none focus:border-indigo-500 focus:ring-2 focus:ring-indigo-100" />
          </label>)}
          {error && <p role="alert" className="text-sm text-red-700">{error}</p>}
          <button disabled={busy} className="w-full rounded-xl bg-indigo-600 py-3 font-semibold text-white hover:bg-indigo-700 disabled:opacity-60">
            {busy ? 'Please wait...' : reset ? 'Save new password' : 'Send reset link'}
          </button>
        </form>}
        {reset && !done && <Link className="block mt-5 text-center text-sm text-indigo-700" to="/forgot-password" replace>Request a new link</Link>}
        <Link className="block mt-5 text-center text-sm font-semibold text-indigo-700" to="/login" replace>Back to sign in</Link>
      </section>
    </main>
  )
}
