import { CheckCheck, Trash2, Inbox } from 'lucide-react';
import { useActionDialog } from '@/components/ui/ActionDialog';
import NotificationItem from './NotificationItem';

function LoadingSkeleton() {
  return (
    <div className="p-3.5 space-y-4" aria-hidden="true">
      {Array.from({ length: 3 }).map((_, i) => (
        <div key={i} className="flex items-start gap-3 animate-pulse">
          <div className="h-8 w-8 rounded-lg bg-[var(--muted)]" />
          <div className="flex-1 space-y-2 pt-0.5">
            <div className="h-3 w-2/3 bg-[var(--muted)] rounded" />
            <div className="h-2.5 w-full bg-[var(--muted)] rounded" />
            <div className="h-2 w-1/4 bg-[var(--muted)] rounded" />
          </div>
        </div>
      ))}
    </div>
  );
}

export default function NotificationDropdown({
  notifications, page, pages, setPage,
  isLoading,
  isError,
  unreadCount,
  onMarkRead,
  onMarkAllRead,
  onDelete,
  onClearAll,
  isMutating,
}) {
  const [ask, dialog] = useActionDialog();
  return (
    <div
      role="menu"
      aria-label="Notifications"
      className="fixed inset-x-2 top-16 sm:absolute sm:left-auto sm:right-0 sm:top-full z-50 mt-2 sm:w-96 max-h-[min(28rem,calc(100dvh-5rem))] flex flex-col rounded-xl border border-[var(--muted)] bg-[var(--card)] shadow-xl overflow-hidden"
    >
      {dialog}
      <div className="flex items-center justify-between px-3.5 py-2.5 border-b border-[var(--muted)]">
        <p className="text-sm font-semibold text-[var(--foreground)]">
          Notifications
          {unreadCount > 0 && (
            <span className="ml-1.5 text-[var(--foreground-muted)] font-normal">({unreadCount} unread)</span>
          )}
        </p>
        <div className="flex items-center gap-1">
          {unreadCount > 0 && (
            <button
              type="button"
              onClick={() => onMarkAllRead()}
              disabled={isMutating}
              className="flex items-center gap-1 rounded px-1.5 py-1 text-xs font-medium text-[var(--accent)] hover:underline disabled:opacity-50 disabled:cursor-not-allowed focus:outline-none focus-visible:ring-2 focus-visible:ring-[var(--accent)]"
            >
              <CheckCheck className="h-3.5 w-3.5" aria-hidden="true" /> Mark all read
            </button>
          )}
          {notifications.length > 0 && (
            <button
              type="button"
              onClick={() => ask({
                title: 'Clear all notifications?', actionLabel: 'Clear all',
                message: 'This removes all notifications across every page in this workspace.',
                kept: 'Uploads and verification results will be kept.',
                onConfirm: () => onClearAll(),
              })}
              disabled={isMutating}
              className="p-1.5 rounded-md text-[var(--foreground-muted)] hover:text-error hover:bg-[color:color-mix(in_srgb,var(--error)_10%,transparent)] disabled:opacity-50 disabled:cursor-not-allowed focus:outline-none focus-visible:ring-2 focus-visible:ring-[var(--accent)]"
              aria-label="Clear all notifications"
              title="Clear all"
            >
              <Trash2 className="h-3.5 w-3.5" aria-hidden="true" />
            </button>
          )}
        </div>
      </div>

      <div className="overflow-y-auto flex-1">
        {isLoading ? (
          <LoadingSkeleton />
        ) : isError && !notifications.length ? (
          <div className="px-3.5 py-8 text-center">
            <p className="text-sm text-error">Couldn't load notifications</p>
            <p className="text-xs text-[var(--foreground-muted)] mt-1">Will retry automatically</p>
          </div>
        ) : notifications.length === 0 ? (
          <div className="px-3.5 py-10 text-center">
            <Inbox className="h-8 w-8 text-[var(--foreground-muted)] mx-auto mb-2" aria-hidden="true" />
            <p className="text-sm text-[var(--foreground-muted)]">No notifications yet</p>
            <p className="text-xs text-[var(--foreground-muted)] mt-1">You're all caught up</p>
          </div>
        ) : (
          <ul>
            {notifications.map((n) => (
              <NotificationItem key={n.id} disabled={isMutating} notification={n} onMarkRead={onMarkRead}
                onDelete={id => ask({
                  title: 'Delete notification?', subject: n.title, actionLabel: 'Delete notification',
                  message: 'This removes the notification from the workspace. Uploads and results stay available.',
                  onConfirm: () => onDelete(id),
                })} />
            ))}
          </ul>
        )}
      </div>
      {pages > 1 && (
        <div className="flex justify-between border-t px-4 py-2 text-sm">
          <button disabled={page === 1} className="disabled:opacity-40" onClick={() => setPage(page - 1)}>Newer</button>
          <span>{page} / {pages}</span>
          <button disabled={page >= pages} className="disabled:opacity-40" onClick={() => setPage(page + 1)}>Older</button>
        </div>
      )}
    </div>
  );
}
