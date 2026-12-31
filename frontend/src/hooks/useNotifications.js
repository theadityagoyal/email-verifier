import { useEffect, useRef, useState } from 'react';
import { useQuery, useMutation, useQueryClient } from '@tanstack/react-query';
import toast from 'react-hot-toast';
import {
  listNotifications,
  markNotificationRead,
  markAllNotificationsRead,
  deleteNotification,
  clearAllNotifications,
} from '@/services/api';

const POLL_INTERVAL_MS = 30000;
const NOTIFICATIONS_QUERY_KEY = ['notifications-list'];

const TOAST_ICON = {
  success: '✅',
  error: '⛔',
  warning: '⚠️',
  info: 'ℹ️',
};

export function useNotifications() {
  const queryClient = useQueryClient();
  const [page, setPage] = useState(1);
  const previousPage = useRef(null);
  const seen = useRef(new Set());

  const query = useQuery({
    queryKey: [...NOTIFICATIONS_QUERY_KEY, 1],
    queryFn: () => listNotifications({ page: 1, size: 20 }),
    refetchInterval: POLL_INTERVAL_MS,
    refetchOnWindowFocus: true,
    staleTime: 15000,
  });

  const pages = Math.max(1, query.data?.pages || 1);
  const current = Math.min(page, pages);
  const history = useQuery({
    queryKey: [...NOTIFICATIONS_QUERY_KEY, current],
    queryFn: () => listNotifications({ page: current, size: 20 }),
    enabled: current > 1,
    staleTime: 15000,
  });
  const displayed = current === 1 ? query : history;

  useEffect(() => {
    if (page > pages) setPage(pages);
  }, [page, pages]);

  useEffect(() => {
    const items = query.data?.items;
    if (!items) return;
    const previous = previousPage.current;
    previousPage.current = items;
    // A deletion can pull an older row onto page one. Compare timestamps
    // against the last unread row, allowing out-of-order commits above it.
    const last = previous?.filter(item => !item.is_read).at(-1);
    for (const item of items) {
      const known = seen.current.has(item.id);
      if (known) seen.current.delete(item.id)
      seen.current.add(item.id)
      if (seen.current.size > 200) seen.current.delete(seen.current.values().next().value)
      if (!previous || known || item.is_read) continue;
      if (previous.length === 20 && last &&
          (item.created_at < last.created_at ||
           (item.created_at === last.created_at && item.id < last.id))) continue;
      toast(item.title, {
        icon: TOAST_ICON[item.type] || TOAST_ICON.info,
        id: 'notification-toast-' + item.id,
        duration: 5000,
      });
    }
  }, [query.data]);

  const invalidate = () =>
    queryClient.invalidateQueries({ queryKey: NOTIFICATIONS_QUERY_KEY });

  const markAsReadMutation = useMutation({
    mutationFn: markNotificationRead,
    onSettled: invalidate,
    onError: () => toast.error('Could not update notifications. Please try again.'),
  });

  const markAllAsReadMutation = useMutation({
    mutationFn: markAllNotificationsRead,
    onSettled: invalidate,
    onError: () => toast.error('Could not update notifications. Please try again.'),
  });

  const deleteOneMutation = useMutation({
    mutationFn: deleteNotification,
    onSettled: invalidate,
    onError: () => toast.error('Could not update notifications. Please try again.'),
  });

  const clearAllMutation = useMutation({
    mutationFn: clearAllNotifications,
    onSettled: invalidate,
    onError: () => toast.error('Could not update notifications. Please try again.'),
  });

  return {
    page: current, pages, setPage,
    notifications: displayed.data?.items || [],
    unreadCount: query.data?.unread_count || 0,
    isLoading: displayed.isLoading,
    isError: displayed.isError,
    error: query.error,
    refetch: query.refetch,
    markAsRead: markAsReadMutation.mutate,
    markAllAsRead: markAllAsReadMutation.mutate,
    deleteOne: deleteOneMutation.mutate,
    clearAll: clearAllMutation.mutate,
    isMutating:
      markAsReadMutation.isPending ||
      markAllAsReadMutation.isPending ||
      deleteOneMutation.isPending ||
      clearAllMutation.isPending,
  };
}