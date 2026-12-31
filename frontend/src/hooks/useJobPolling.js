import { useCallback, useEffect, useRef } from 'react'
import { useQueryClient } from '@tanstack/react-query'
import { listJobs } from '@/services/api'
import { reportError } from '@/utils/errorReporter'
import { active, finished, pollBatches } from '@/utils/jobPolling'

export function useJobPolling({jobs, polling, trackedId, isTabVisible, setJobs, setPolling, setCancellingIds}) {
  const queryClient = useQueryClient()
  const current = useRef({jobs, polling})
  const failures = useRef({})
  useEffect(() => { current.current = {jobs, polling} }, [jobs, polling])

  const apply = useCallback((ids, rows, error) => {
    const updates = new Map(rows.map(job => [job.job_id, job]))
    const stop = new Set(), removed = new Set()
    for (const id of ids) {
      const job = updates.get(id)
      if (job && (active(job) || finished(job))) {
        delete failures.current[id]
        if (finished(job)) stop.add(id)
        updates.set(id, {...job, disconnected: false})
        continue
      }
      updates.delete(id)
      const count = (failures.current[id] || 0) + 1
      failures.current[id] = count
      if (count < 3) continue
      if (!error && !job) {
        removed.add(id)
        stop.add(id)
        delete failures.current[id]
      } else {
        updates.set(id, {disconnected: true})
      }
    }
    if (error) reportError('BulkUploadPage.pollJobs', error)
    setJobs(prev => prev.filter(row => !removed.has(row.job_id)).map(row =>
      updates.has(row.job_id) ? {...row, ...updates.get(row.job_id)} : row))
    if (stop.size) {
      const clear = prev => {
        const next = {...prev}
        for (const id of stop) delete next[id]
        return next
      }
      setPolling(clear)
      setCancellingIds(clear)
      for (const key of ['dashboard-stats','emails','domains','domain-details','jobs']) {
        queryClient.invalidateQueries({queryKey: [key]})
      }
    }
  }, [queryClient, setJobs, setPolling, setCancellingIds])

  useEffect(() => {
    if (!isTabVisible) return
    const controller = new AbortController()
    function schedule(interval, select, receive) {
      let running = false
      return setInterval(async () => {
        if (running) return
        const {jobs, polling} = current.current
        const ids = jobs.filter(job => job.job_id !== trackedId && select(job, polling)).map(job => job.job_id)
        running = true
        try {
          await pollBatches(ids, listJobs, controller.signal, receive)
        } finally {
          running = false
        }
      }, interval)
    }
    const activeTimer = schedule(2000, (job, flags) => active(job) && flags[job.job_id], apply)
    const retries = job => job.status === 'completed' && job.retry_pending > 0
    const retryTimer = schedule(60000, retries, (_, rows, error) => {
      if (error) return reportError('BulkUploadPage.retryProgress', error)
      const updates = new Map(rows.filter(job => job.status === 'completed').map(job => [job.job_id, job]))
      setJobs(prev => prev.map(job => retries(job) && updates.has(job.job_id) ? updates.get(job.job_id) : job))
    })
    return () => {
      controller.abort()
      clearInterval(activeTimer)
      clearInterval(retryTimer)
    }
  }, [apply, isTabVisible, trackedId, setJobs])

  const pollJob = useCallback((id, snapshot) => apply([id], [snapshot]), [apply])
  return {pollJob, pollFailuresRef: failures}
}
