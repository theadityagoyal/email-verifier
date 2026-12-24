import { useState } from 'react'
import { useQuery } from '@tanstack/react-query'
import { Users } from 'lucide-react'
import { auth } from '@/services/session'

export default function TeamMembers() {
  const team = useQuery({ queryKey: ['members'], queryFn: () => auth('members') })
  const [busy, setBusy] = useState(false)
  const [message, setMessage] = useState('')
  async function add(event) {
    event.preventDefault()
    const form = event.currentTarget
    setBusy(true)
    setMessage('')
    try {
      await auth('members', Object.fromEntries(new FormData(form)))
      form.reset()
      setMessage('Member added. Share their login details privately.')
      await team.refetch()
    } catch (error) {
      setMessage(error.message)
    } finally {
      setBusy(false)
    }
  }
  return (
    <section className="card space-y-4">
      <h2 className="flex gap-2 items-center font-semibold text-sm"><Users size={16} /> Team members</h2>
      <p className="text-sm text-[var(--foreground-muted)]">Members can manage shared verification data. Only the admin can add members and manage API keys.</p>
      {team.error && <p role="alert">Could not load members.</p>}
      <ul className="divide-y divide-[var(--border)]">
        {team.data?.map(person => <li key={person.email} className="flex justify-between gap-3 py-2 text-sm">
          <span className="truncate">{person.email}</span><span className="capitalize">{person.role}</span>
        </li>)}
      </ul>
      <form onSubmit={add} className="grid gap-3">
        <label className="text-sm">Work email
          <input className="input mt-1 w-full" name="email" type="email" autoComplete="off" maxLength={254} required />
        </label>
        <label className="text-sm">Member password
          <input className="input mt-1 w-full" name="password" type="password" minLength={12} maxLength={256} placeholder="At least 12 characters" autoComplete="new-password" required />
        </label>
        <button disabled={busy} className="rounded-lg px-4 py-2 bg-indigo-600 text-white justify-self-start">{busy ? 'Adding...' : 'Add member'}</button>
        {message && <p className="text-sm" role="status">{message}</p>}
      </form>
    </section>
  )
}
