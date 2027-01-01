import { useEffect, useRef, useSyncExternalStore } from 'react'
import { useQuery, useQueryClient } from '@tanstack/react-query'
import { liveStatus } from '@/services/api'
import { useIsTabVisible } from '@/hooks/useIsTabVisible'
import { changedScopes, liveKey, refreshChanged, refreshInterval } from '@/utils/liveRefresh'

export default function LiveStatus() {
  const client = useQueryClient()
  const cache = client.getQueryCache()
  const visible = useIsTabVisible()
  const previous = useRef(client.getQueryData(liveKey)?.versions)
  const status = useQuery({
    queryKey:liveKey, queryFn:({signal})=>liveStatus(signal),
    enabled:visible, staleTime:0, retry:false,
    refetchInterval:q=>visible ? refreshInterval(q.state.data) : false,
    refetchOnReconnect:'always', refetchOnWindowFocus:'always',
  })
  const {data, dataUpdatedAt, refetch} = status
  useEffect(()=>{
    if (!visible) return
    const focus = () => {
      if (document.visibilityState === 'visible') refetch({cancelRefetch:false})
    }
    window.addEventListener('focus', focus)
    return () => window.removeEventListener('focus', focus)
  }, [visible, refetch])
  useEffect(()=>{
    if (!visible || !data) return
    const changes = changedScopes(previous.current ?? data.versions, data.versions)
    previous.current = data.versions
    refreshChanged(client, changes)
  }, [client, data, dataUpdatedAt, visible])

  const failed = useSyncExternalStore(
    notify=>cache.subscribe(notify),
    ()=>cache.getAll().some(q=>q.isActive() && q.state.status==='error' && q.state.data!==undefined),
    ()=>false)
  const time = dataUpdatedAt ? new Date(dataUpdatedAt).toLocaleTimeString() : ''
  return <span role="status" className={'mr-2 text-xs tabular-nums '+(failed || status.isError?'text-warning':'text-[var(--foreground-muted)]')}>
    {failed || status.isError ? (time?'Refresh failed · Showing saved data':'Live updates unavailable') :
      time && <>Last updated <time dateTime={new Date(dataUpdatedAt).toISOString()}>{time}</time></>}
  </span>
}
