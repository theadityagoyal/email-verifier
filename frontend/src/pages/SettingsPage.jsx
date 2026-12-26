import { Copy, KeyRound, LogOut, Moon, Sun, User } from 'lucide-react'
import { Link } from 'react-router-dom'
import toast from 'react-hot-toast'
import SmtpHealth from '@/components/SmtpHealth'
import TeamMembers from '@/components/TeamMembers'
import { useWorkspace } from '@/Workspace'
import { useTheme, toggleTheme } from '@/styles/theme'

export function WorkspaceSettings({user,signOut,dark}) {
  const admin = user.role === 'admin'
  async function copyOrganization(){
    try {
      await navigator.clipboard.writeText(user.organization)
      toast.success('Organization ID copied')
    } catch { toast.error('Select the organization ID to copy it manually.') }
  }
  return <div className="max-w-6xl mx-auto space-y-5">
    <header>
      <h1 className="text-2xl font-bold">Settings</h1>
      <p className="mt-1 text-sm text-[var(--foreground-muted)]">
        {admin ? 'Manage your account, team and verification services.' : 'Manage your account and appearance.'}
      </p>
    </header>
    <div className={'grid gap-5 items-start '+(admin?'lg:grid-cols-[minmax(18rem,2fr)_minmax(0,3fr)]':'max-w-xl')}>
      <div className="space-y-5 min-w-0 text-sm">
        <section className="card space-y-4">
          <h2 className="flex items-center gap-2 font-semibold"><User size={16}/>Account</h2>
          <div className="flex items-center gap-3">
            <span className="rounded-full shrink-0 h-11 w-11 grid place-items-center bg-violet-500/10 text-[var(--primary)] font-bold">{user.initials}</span>
            <div className="min-w-0 break-words"><strong>{user.name}</strong>
              <p className="text-[var(--foreground-muted)]">{user.email}</p>
            </div>
          </div>
          <dl className="border-y py-3 space-y-3">
            <div className="flex justify-between gap-2 items-center">
              <dt>Organization ID</dt>
              <dd className="flex items-center min-w-0 gap-1"><code className="break-all select-all">{user.organization}</code>
                <button aria-label="Copy organization ID" className="p-2 rounded hover:bg-[var(--muted)]" onClick={copyOrganization}><Copy size={15}/></button>
              </dd>
            </div>
            <div className="flex justify-between"><dt>Role</dt><dd className="capitalize font-medium">{user.role}</dd></div>
          </dl>
          <button className="flex items-center gap-2 text-error font-medium" onClick={signOut}><LogOut size={15}/>Sign out</button>
        </section>
        <section className="card space-y-3">
          <h2 className="font-semibold">Appearance</h2>
          <div className="grid grid-cols-2 gap-2">
            {[[Sun,'Light',false],[Moon,'Dark',true]].map(([Icon,label,value])=>
              <button key={label} aria-pressed={dark===value} onClick={()=>{if(dark!==value) toggleTheme()}}
                className={'rounded-lg border p-3 flex justify-center items-center gap-2 '+(dark===value?'border-[var(--primary)] bg-violet-500/10 text-[var(--primary)]':'')}>
                <Icon size={16}/>{label}
              </button>)}
          </div>
        </section>
        {admin && <section className="card space-y-3">
          <h2 className="flex gap-2 items-center font-semibold"><KeyRound size={16}/>Developer access</h2>
          <div className="flex flex-wrap gap-4 text-[var(--primary)] font-medium">
            <Link to="/admin/api-keys">Manage API keys</Link>
            <a href="/api-guide.html" target="_blank" rel="noreferrer">API guide</a>
          </div>
        </section>}
      </div>
      {admin && <div className="min-w-0 space-y-5"><SmtpHealth/><TeamMembers/></div>}
    </div>
  </div>
}

export default function SettingsPage(){
  const {user,signOut} = useWorkspace()
  const {dark} = useTheme()
  return <WorkspaceSettings user={user} signOut={signOut} dark={dark}/>
}
