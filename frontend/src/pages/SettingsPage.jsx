import SmtpHealth from '@/components/SmtpHealth'
import TeamMembers from '@/components/TeamMembers';
import { motion } from 'framer-motion';
import { Settings as SettingsIcon, User, Moon, KeyRound } from 'lucide-react';
import { Link } from 'react-router-dom';
import { useWorkspace } from '@/Workspace';
import { APP_INFO } from '@/utils/appConfig';
import ThemeToggle from '@/components/layout/ThemeToggle';

export default function SettingsPage() {
  const { user, signOut } = useWorkspace();
  return (
    <div className="max-w-2xl space-y-6">
      <motion.div initial={{ opacity: 0, y: -10 }} animate={{ opacity: 1, y: 0 }}>
        <div className="flex items-center gap-3 mb-1">
          <div className="p-2 rounded-xl bg-[color:color-mix(in_srgb,var(--primary)_10%,transparent)] text-[var(--primary)]">
            <SettingsIcon className="h-5 w-5" />
          </div>
          <h1 className="text-2xl font-bold text-[var(--foreground)]">Settings</h1>
        </div>
        <p className="text-sm text-[var(--foreground-muted)]">
          Basic preferences for this workspace.
        </p>
      </motion.div>

      <div className="card space-y-4">
        <div className="flex items-center gap-2 text-sm font-semibold text-[var(--foreground)]">
          <User className="h-4 w-4" /> Account
        </div>
        <div className="flex items-center gap-3 rounded-xl border border-[var(--muted)] p-3">
          <div className="h-10 w-10 rounded-full bg-gradient-to-r from-indigo-500 to-violet-600 text-white flex items-center justify-center text-xs font-semibold">
            {user.initials}
          </div>
          <div>
            <p className="text-sm font-medium text-[var(--foreground)]">{user.name}</p>
            <p className="text-xs text-[var(--foreground-muted)]">{user.email}</p>
            <p className="text-xs mt-1">Organization ID <strong>{user.organization}</strong> ? {user.role}</p>
          </div>
        </div>
        <p className="text-xs text-[var(--foreground-muted)]">
          <button className="text-error font-medium" onClick={signOut}>Sign out</button>
        </p>
      </div>

      <div className="card space-y-4">
        <div className="flex items-center gap-2 text-sm font-semibold text-[var(--foreground)]">
          <Moon className="h-4 w-4" /> Appearance
        </div>
        <div className="flex items-center justify-between rounded-xl border border-[var(--muted)] p-3">
          <div>
            <p className="text-sm font-medium text-[var(--foreground)]">Theme</p>
            <p className="text-xs text-[var(--foreground-muted)]">Switch between light and dark mode</p>
          </div>
          <ThemeToggle />
        </div>
      </div>

      {user.role === 'admin' && <>
      <SmtpHealth />
      <TeamMembers />
      <div className="card space-y-4">
        <div className="flex items-center gap-2 text-sm font-semibold text-[var(--foreground)]">
          <KeyRound className="h-4 w-4" /> Developer API
        </div>
        <p className="text-sm text-[var(--foreground-muted)]">
          Manage external API keys for programmatic access.
        </p>
        <Link to="/admin/api-keys" className="text-sm font-medium text-[var(--accent)] hover:underline">
          Go to API Keys admin →
        </Link>
      </div>

      </>}

      <p className="text-xs text-[var(--foreground-muted)] text-center">{APP_INFO.name} {APP_INFO.version}</p>
    </div>
  );
}
