import {useCallback, useMemo} from 'react'
import {useInfiniteQuery, useQueryClient} from '@tanstack/react-query'
import {listJobs} from '@/services/api'
import {HISTORY_BATCH, normalizeJobsList} from '@/utils/jobPolling'

const historyKey = ['jobs','initial']

export function useJobHistory(enabled) {
  const client = useQueryClient()
  const query = useInfiniteQuery({
    queryKey:historyKey, initialPageParam:0, enabled, staleTime:1000,
    queryFn:async ({signal,pageParam})=>normalizeJobsList(await listJobs({offset:pageParam,size:HISTORY_BATCH},signal)),
    getNextPageParam:(last, pages)=>last.length===HISTORY_BATCH ? pages.length*HISTORY_BATCH : undefined,
  })
  const jobs = useMemo(()=>[...new Map((query.data?.pages.flat() ?? []).map(j=>[j.job_id,j])).values()], [query.data])
  const setJobs = useCallback(update=>client.setQueryData(historyKey, old=>{
    if (!old) return old
    const rows = update(old.pages.flat())
    return {...old,pages:old.pages.map((_,i)=>rows.slice(i*HISTORY_BATCH,(i+1)*HISTORY_BATCH))}
  }),[client])
  return {jobs,setJobs,isLoadingJobs:query.isLoading,loadError:query.isError,reload:query.refetch,
    hasOlder:query.hasNextPage,loadingOlder:query.isFetchingNextPage,
    loadOlder:()=>query.fetchNextPage({cancelRefetch:false})}
}
