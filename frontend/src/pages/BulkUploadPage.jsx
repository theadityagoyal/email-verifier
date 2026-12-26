import { refreshAfterDelete } from '@/utils/refreshAfterDelete'
import { useSearchParams } from 'react-router-dom';
import { useState, useCallback, useRef, useEffect, useMemo } from 'react';

import { useMutation, useQueryClient } from '@tanstack/react-query';
import toast from 'react-hot-toast';
import { Upload as UploadIcon } from 'lucide-react';

import { previewBulk, bulkUpload, getJobStatus, listJobs, deleteJob, cancelJob, retryJob } from '@/services/api';
import { reportError } from '@/utils/errorReporter';

import { previewUploadFile } from '@/utils/csvPreview';
import { compareUploadNames, getStatusOrder, matchesDateFilter } from '@/utils/jobUtils';
import { useIsTabVisible } from '@/hooks/useIsTabVisible';

import UploadZone from '@/components/bulk/UploadZone';
import TopStatsRow from '@/components/bulk/TopStatsRow';
import HistoryToolbar from '@/components/bulk/HistoryToolbar';
import HistoryPagination from '@/components/bulk/HistoryPagination';
import JobActivity from '@/components/bulk/JobActivity';
import JobCard from '@/components/bulk/JobCard';

const MAX_FILE_SIZE = 50 * 1024 * 1024; // 50MB

// FIX (audit #11, preserved from original): a single failed poll (transient
// wifi blip, one-off 502) used to immediately flip the job to status:
// 'failed' on the client, even though the job was still healthy
// server-side. We tolerate a few consecutive poll failures before giving up.
const MAX_CONSECUTIVE_POLL_FAILURES = 3;
const HISTORY_BATCH = 50;
const PAGE_SIZE_OPTIONS = [10, 20, 50];

const isValidUploadFile = (file) =>
  file && (/\.(csv|xlsx|xls)$/i.test(file.name));

const normalizeJobsList = (data) => {
  if (Array.isArray(data)) return data;
  if (data && Array.isArray(data.jobs)) return data.jobs;
  if (data && Array.isArray(data.results)) return data.results;
  if (data && Array.isArray(data.items)) return data.items;
  console.warn('listJobs() returned an unexpected shape, defaulting to empty list:', data);
  return [];
};

const isValidStatus = (status) => {
  return ['pending', 'processing', 'completed', 'failed', 'cancelled'].includes(status);
};

export default function BulkUploadPage() {
  const [dragActive, setDragActive] = useState(false);
  const [selectedFile, setSelectedFile] = useState(null);
  const [forceFresh, setForceFresh] = useState(false);
  const [splitMultiple,setSplitMultiple] = useState(false)
  const [filePreview, setFilePreview] = useState(null);
  const [jobs, setJobs] = useState([]);
  const [isLoadingJobs, setIsLoadingJobs] = useState(true);
  const [loadError,setLoadError] = useState(false);
  const [reload,setReload] = useState(0);
  const [expandedJob, setExpandedJob] = useState(null);
  const [polling, setPolling] = useState({});

  // Tab visibility optimization — pause polling when tab is hidden
  const isTabVisible = useIsTabVisible();

  // History toolbar state — additive, doesn't change any existing behaviour.
  const [dateFilter, setDateFilter] = useState('all');
  const [statusFilter, setStatusFilter] = useState('all');
  const [params, setParams] = useSearchParams()
  const [search, setSearch] = useState(()=>params.get('job_id') || '')
  const queryId = search.trim().toLowerCase();
  const trackedId = /^[a-f0-9]{8}-(?:[a-f0-9]{4}-){3}[a-f0-9]{12}$/.test(queryId) ? queryId : null;
  const [sortBy, setSortBy] = useState('status'); // 'status' = same default ordering as the original page (active jobs bubble to top)
  const [page, setPage] = useState(1);
  const [pageSize, setPageSize] = useState(10);

  const [cancellingIds, setCancellingIds] = useState({});
  const fileInputRef = useRef(null);
  const queryClient = useQueryClient();

  const [hasOlder, setHasOlder] = useState(false);
  const [loadingOlder, setLoadingOlder] = useState(false);
  const pendingPolls = useRef(new Set());
  const loadOlder = async () => {
    setLoadingOlder(true);
    try {
      const older = normalizeJobsList(await listJobs({ offset: jobs.length, size: HISTORY_BATCH }));
      setHasOlder(older.length === HISTORY_BATCH);
      setJobs(prev => {
        const ids = new Set(prev.map(job => job.job_id));
        return [...prev, ...older.filter(job => !ids.has(job.job_id))];
      });
      const active = older.filter(job => ['processing', 'pending'].includes(job.status));
      setPolling(prev => ({ ...prev, ...Object.fromEntries(active.map(job => [job.job_id, true])) }));
    } catch {
      toast.error('Could not load older uploads');
    } finally {
      setLoadingOlder(false);
    }
  };

  const jobsRef = useRef(jobs);
  const pollingRef = useRef(polling);
  // FIX (audit #11): tracks consecutive poll failures per job_id, reset on
  // any successful poll.
  const pollFailuresRef = useRef({});
  useEffect(() => { jobsRef.current = jobs; }, [jobs]);
  useEffect(() => { pollingRef.current = polling; }, [polling]);

  useEffect(() => {
    let cancelled = false;
    async function loadExistingJobs() {
      setIsLoadingJobs(true);
      setLoadError(false);
      try {
        const data = await queryClient.fetchQuery({
          queryKey: ['jobs', 'initial'],
          queryFn: ({signal}) => listJobs({size:HISTORY_BATCH}, signal),
          staleTime: reload ? 0 : 1000,
        });
        if (cancelled) return;
        const jobsArray = normalizeJobsList(data);
        setHasOlder(jobsArray.length === HISTORY_BATCH);
        setJobs(prev=>[...prev.filter(row=>!jobsArray.some(j=>j.job_id===row.job_id)),...jobsArray]);
        const pollingMap = {};
        jobsArray.forEach((job) => {
          if (job.status === 'pending' || job.status === 'processing') {
            pollingMap[job.job_id] = true;
          }
        });
        setPolling(prev=>({...prev,...pollingMap}));
      } catch (err) {
        if(cancelled) return;
        setLoadError(true);
        reportError('BulkUploadPage.loadExistingJobs', err);
        toast.error('Failed to load upload history');
      } finally {
        if (!cancelled) setIsLoadingJobs(false);
      }
    }
    loadExistingJobs();
    return () => { cancelled = true; };
  }, [reload]);

  // Local previews never submit file contents.
  useEffect(() => {
    setSplitMultiple(false)
    if (!selectedFile) {
      setFilePreview(null);
      return;
    }
    // File size check before reading file for preview
    if (selectedFile.size > MAX_FILE_SIZE) {
      toast.error('File too large. Maximum size is 50 MB.');
      setFilePreview(null);
      return;
    }
    let cancelled = false;
    setFilePreview({ loading: true });
    previewUploadFile(selectedFile)
      .then((result) => {
        if (!cancelled) setFilePreview({ loading: false, ...result });
      })
      .catch((err) => {
        reportError('BulkUploadPage.filePreview', err);
        if (!cancelled) setFilePreview({ loading: false, supported: false });
      });
    return () => { cancelled = true; };
  }, [selectedFile]);

  async function inspectFile(){
    const file = selectedFile
    setFilePreview(prev=>({...prev,loading:true}))
    try {
      const result = await previewBulk(file)
      setFilePreview({...result,inspected:true})
    } catch(err) {
      setFilePreview(prev=>({...prev,loading:false}))
      toast.error(err.message || 'Could not preview addresses.')
    }
  }

  const uploadMutation = useMutation({
    mutationFn: ({ file, forceFresh }) => bulkUpload(file, forceFresh, splitMultiple),
    onSuccess: (data) => {
      const newJob = {
        job_id: data.job_id,
        status: data.status || 'pending',
        force_fresh:forceFresh,
        file_name: splitMultiple ? selectedFile.name.replace(/\.[^.]+$/, '-split.csv') : selectedFile?.name || 'Unknown',
        created_at: data.created_at || new Date().toISOString(),
        total: data.total_emails ?? 0,
        processed: 0,
        progress_percent: 0,
        cancel_requested: false,
        duplicate_emails_removed: data.duplicate_emails_removed ?? 0,
      };
      setSelectedFile(null);
      setForceFresh(false)
      setSearch(''); setDateFilter('all'); setStatusFilter('all'); setSortBy('status'); setPage(1)
      setJobs(prev => [newJob, ...prev.filter(job=>job.job_id!==newJob.job_id)]);
      setPolling(prev => ({ ...prev, [newJob.job_id]: true }));
      for (const key of ['dashboard-stats','emails','domains','domain-details','jobs']) queryClient.invalidateQueries({queryKey:[key]});
      toast.success('File uploaded successfully!');
    },
    onError: (error) => {
      reportError('BulkUploadPage.upload', error);
      toast.error(`Upload failed: ${error.message}`);
    },
  });

  // FIX (audit #11, preserved): retry-with-backoff. A single failed poll no
  // longer immediately marks the job as failed — only after
  // MAX_CONSECUTIVE_POLL_FAILURES consecutive failures do we give up, and
  // even then we do one last direct getJobStatus() confirmation attempt
  // first in case the job actually did finish/fail server-side.
  const pollJob = useCallback(async (jobId, snapshot) => {
    if (pendingPolls.current.has(jobId)) return;
    pendingPolls.current.add(jobId);
    try {
      const data = snapshot || await getJobStatus(jobId);
      pollFailuresRef.current[jobId] = 0;

      setJobs(prev =>
        prev.map(job => {
          if (job.job_id !== jobId) return job;

          if(!isValidStatus(data.status)) return job
          return {...job,...data,disconnected:false};
        })
      );

      if (data.status === 'completed' || data.status === 'failed' || data.status === 'cancelled') {
        setPolling(prev => ({ ...prev, [jobId]: false }));
        setCancellingIds(prev => {
          if (!prev[jobId]) return prev;
          const next = { ...prev };
          delete next[jobId];
          return next;
        });
        for (const key of ['dashboard-stats','emails','domains','domain-details','jobs']) queryClient.invalidateQueries({queryKey:[key]});
      }
    } catch (err) {
      const failures = (pollFailuresRef.current[jobId] || 0) + 1;
      pollFailuresRef.current[jobId] = failures;
      reportError('BulkUploadPage.pollJob', err, { jobId, consecutiveFailures: failures });

      if (failures < MAX_CONSECUTIVE_POLL_FAILURES) {
        // Transient — keep polling, don't touch job status yet.
        return;
      }

      if (err.status === 404) {
        setPolling(prev => ({ ...prev, [jobId]: false }));
        setJobs(prev => prev.filter(job => job.job_id !== jobId));
      } else {
        setJobs(prev => prev.map(job => job.job_id === jobId ? { ...job, disconnected: true } : job));
      }
    } finally {
      pendingPolls.current.delete(jobId);
    }
  }, [queryClient]);

  useEffect(() => {
    if (!isTabVisible) return;
    const interval = setInterval(() => {
      jobsRef.current.forEach((job) => {
        if (job.job_id !== trackedId && pollingRef.current[job.job_id] && (job.status === 'pending' || job.status === 'processing')) {
          pollJob(job.job_id);
        }
      });
    }, 2000);
    return () => clearInterval(interval);
  }, [pollJob, isTabVisible, trackedId]);

  useEffect(() => {
    if (!isTabVisible) return
    let stopped = false, running = false
    const timer = setInterval(async () => {
      if (running) return
      const pending = jobsRef.current.filter(job=>job.status==='completed' && job.retry_pending>0 && job.job_id!==trackedId)
      if (!pending.length) return
      try {
        running = true
        const latest = pending.length === 1
          ? [await getJobStatus(pending[0].job_id)]
          : normalizeJobsList(await listJobs({offset:0,size:Math.min(500,jobsRef.current.length)}))
        if (stopped) return
        const updates = new Map(latest.filter(j=>j.status==='completed').map(j=>[j.job_id,j]))
        setJobs(prev=>prev.map(j=>j.retry_pending && updates.has(j.job_id)?updates.get(j.job_id):j))
      } catch(err){ reportError('BulkUploadPage.retryProgress',err) }
      finally { running = false }
    },60000)
    return ()=>{ stopped = true; clearInterval(timer) }
  },[isTabVisible,trackedId])

  const validateAndSetFile = useCallback((file) => {
    if (!file) return;
    if (!file.size) {toast.error('This file is empty.');return}
    if (file.size > MAX_FILE_SIZE) {
      toast.error('File too large. Maximum size is 50 MB.');
      return;
    }
    if (!isValidUploadFile(file)) {
      toast.error('Please upload a CSV or Excel (.xlsx/.xls) file');
      return;
    }
    setFilePreview(null);
    setSelectedFile(file);
  }, []);

  const handleDrag = useCallback((e) => {
    e.preventDefault();
    e.stopPropagation();
    if (e.type === 'dragenter' || e.type === 'dragover') setDragActive(true);
    else if (e.type === 'dragleave') setDragActive(false);
  }, []);

  const handleDrop = useCallback((e) => {
    e.preventDefault();
    e.stopPropagation();
    setDragActive(false);
    if(e.dataTransfer.files.length>1) return toast.error('Choose one file at a time.')
    validateAndSetFile(e.dataTransfer.files?.[0]);
  }, [validateAndSetFile]);

  const handleFileSelect = useCallback((e) => {
    validateAndSetFile(e.target.files?.[0]);
    if (fileInputRef.current) fileInputRef.current.value = '';
  }, [validateAndSetFile]);

  const handleUpload = useCallback(() => {
    if (selectedFile && !uploadMutation.isPending) uploadMutation.mutate({ file: selectedFile, forceFresh });
  }, [selectedFile, forceFresh, uploadMutation]);

  const handleRemoveFile = useCallback(() => {
    setSelectedFile(null);
    setForceFresh(false);
    if (fileInputRef.current) fileInputRef.current.value = '';
  }, []);

  const handleRetry = useCallback(async (jobId) => {
    try {
      await retryJob(jobId);
      pollFailuresRef.current[jobId] = 0;
      setPolling(prev => ({ ...prev, [jobId]: true }));
      // Optimistically update job status to 'processing' so UI updates immediately
      setJobs(prev => prev.map(job => job.job_id === jobId ? { ...job, status: 'processing', progress_percent: 0, processed:0, verified:0, risky:0, unknown:0, invalid:0, reused_results:0, newly_verified:0, dns_checks_saved:0, smtp_checks_saved:0, started_at:null, completed_at:null, estimated_time_remaining:null, cancel_requested: false, error_message: null } : job));
    } catch (err) {
      reportError('BulkUploadPage.retryJob', err, { jobId });
      toast.error(err.message || 'Failed to retry job');
    }
  }, []);

  const deletingJobs = useRef(new Set())
  const handleDelete = useCallback(async (jobId) => {
    if (deletingJobs.current.has(jobId)) return
    const name = jobsRef.current.find(job=>job.job_id===jobId)?.file_name || jobId
    if (!window.confirm('Permanently delete '+name+'? This removes the original file, saved results, retries, upload notifications and addresses unique to this upload. Addresses shared with other uploads are kept.')) return
    deletingJobs.current.add(jobId)
    const progress = toast.loading('Checking shared addresses and deleting upload...')
    try {
      const result = await deleteJob(jobId)
      if (params.get('job_id')===jobId) {
        const next = new URLSearchParams(params)
        next.delete('job_id')
        setParams(next, {replace:true})
      }
      setSearch(old=>old.trim().toLowerCase()===jobId?"":old);
      queryClient.removeQueries({queryKey:["job-activity",jobId]});
      setJobs(prev => prev.filter(job => job.job_id !== jobId));
      setPolling(prev => {
        const next = { ...prev };
        delete next[jobId];
        return next;
      });
      await refreshAfterDelete(queryClient, jobId)
      if (result.cleanup_pending) toast.error('Upload removed. Original file cleanup still needs administrator attention.')
      else toast.success('Upload deleted. '+result.emails_deleted+' addresses removed, '+result.shared_kept+' shared addresses kept.')
    } catch (err) {
      reportError('BulkUploadPage.deleteJob', err, { jobId });
      toast.error(err.status===409 ? err.message : 'Could not confirm deletion. Refresh upload history before trying again.')
    } finally {
      deletingJobs.current.delete(jobId)
      toast.dismiss(progress)
    }
  }, [queryClient,params,setParams]);

  // Graceful cancellation — asks the backend to stop submitting new work.
  // The job's status flips to 'cancelled' asynchronously once the worker
  // notices (existing 2s poll picks that up); here we just mark it
  // "cancelling" locally so the button reflects that immediately, and
  // refresh dashboard stats right away per spec.
  const handleCancel = useCallback(async (jobId) => {
    if (!window.confirm('Cancel this upload? Emails already processed will be kept — only remaining, not-yet-started emails are skipped.')) return;

    setCancellingIds(prev => ({ ...prev, [jobId]: true }));
    try {
      await cancelJob(jobId);
      setJobs(prev => prev.map(job => job.job_id === jobId ? { ...job, cancel_requested: true } : job));
      pollFailuresRef.current[jobId] = 0;
      setPolling(prev => ({ ...prev, [jobId]: true })); // ensure polling stays on to catch the transition
      for (const key of ['dashboard-stats','emails','domains','domain-details','jobs']) queryClient.invalidateQueries({queryKey:[key]});
      toast.success('Cancellation requested — finishing in-flight emails…');
    } catch (err) {
      reportError('BulkUploadPage.cancelJob', err, { jobId });
      toast.error(err.message || 'Failed to cancel upload');
      setCancellingIds(prev => {
        const next = { ...prev };
        delete next[jobId];
        return next;
      });
    }
  }, [queryClient]);

  const reset = ()=>{setSearch('');setDateFilter('all');setStatusFilter('all');setSortBy('status');setPage(1)}

  const handleToggleExpand = useCallback((jobId) => {
    setExpandedJob(prev => (prev === jobId ? null : jobId));
  }, []);

  // Reset to page 1 whenever a filter/search/sort changes, so the user
  // never lands on an empty out-of-range page.
  useEffect(() => {
    setPage(1);
  }, [dateFilter, statusFilter, search, sortBy]);

  const visibleJobs = useMemo(() => {
    const jobsArray = Array.isArray(jobs) ? jobs : [];
    let list = jobsArray.filter(job => matchesDateFilter(job, dateFilter));

    if (statusFilter !== 'all') {
      list = list.filter(job => job.status === statusFilter);
    }

    if (search.trim()) {
      const q = search.trim().toLowerCase();
      list = list.filter(job =>
        (job.file_name || '').toLowerCase().includes(q) ||
        (job.job_id || '').toLowerCase().includes(q)
      );
    }

    const order = getStatusOrder();
    return list.sort((a, b) => {
      if (sortBy === 'az') return compareUploadNames(a,b);
      if (sortBy === 'za') return compareUploadNames(b,a);
      if (sortBy === 'volume') return b.total-a.total;
      if (sortBy === 'oldest') return (a.created_at || '').localeCompare(b.created_at || '');
      if (sortBy === 'newest') return (b.created_at || '').localeCompare(a.created_at || '');
      // 'status' (default) — same ordering the original page always used:
      // active jobs bubble to the top, then newest first.
      const sa = order[a.status] ?? 99;
      const sb = order[b.status] ?? 99;
      if (sa !== sb) return sa - sb;
      return (b.created_at || '').localeCompare(a.created_at || '');
    });
  }, [jobs, dateFilter, statusFilter, search, sortBy]);

  useEffect(()=>{ setPage(p=>Math.min(p,Math.max(1,Math.ceil(visibleJobs.length/pageSize)))) },[visibleJobs.length,pageSize])

  const paginatedJobs = useMemo(() => {
    const start = (page - 1) * pageSize;
    return visibleJobs.slice(start, start + pageSize);
  }, [visibleJobs, page, pageSize]);

  const hasActiveFilters = search || statusFilter !== 'all' || dateFilter !== 'all';

  return (
    <div className="space-y-5 min-w-0">
      <header className="flex flex-wrap items-center justify-between gap-3">
        <h1 className="text-3xl font-bold">Bulk upload</h1>
        <a download="email-template.csv" href="data:text/csv;charset=utf-8,email%0D%0Auser%40example.com%0D%0A" className="text-sm font-medium text-[var(--primary)] hover:underline">Download CSV template</a>
      </header>
      <UploadZone
          dragActive={dragActive}
          onDragEnter={handleDrag}
          onDragLeave={handleDrag}
          onDragOver={handleDrag}
          onDrop={handleDrop}
          fileInputRef={fileInputRef}
          onFileSelect={handleFileSelect}
          selectedFile={selectedFile}
          preview={filePreview}
          split={splitMultiple} onSplit={setSplitMultiple} inspect={inspectFile}
          onRemoveFile={handleRemoveFile}
          onUpload={handleUpload}
          uploadPending={uploadMutation.isPending}
          maxFileSizeMB={50}
          forceFresh={forceFresh}
          onForceFreshChange={setForceFresh}
        />
      <section className="space-y-4">
        <div className="flex flex-wrap items-center justify-between gap-2">
          <h2 className="text-xl font-semibold">Upload history</h2>
          <span className="text-sm text-[var(--foreground-muted)]">{!trackedId && !isLoadingJobs && !loadError && (visibleJobs.length+' of '+jobs.length+(hasOlder?' loaded uploads':' uploads'))}</span>
        </div>

        {jobs.some(job => job.disconnected) && (
          <p role="status" className="text-warning">Connection lost. Showing last known progress and retrying automatically.</p>
        )}
        {!trackedId && hasOlder && <button disabled={loadingOlder} className="underline" onClick={loadOlder}>
          {loadingOlder ? 'Loading...' : 'Load older uploads'}
        </button>}
        <HistoryToolbar tracking={!!trackedId}
          search={search}
          onSearchChange={setSearch}
          dateFilter={dateFilter}
          onDateFilterChange={setDateFilter}
          statusFilter={statusFilter}
          onStatusFilterChange={setStatusFilter}
          sortBy={sortBy}
          onSortChange={setSortBy}
          reset={reset}
        />

        {trackedId ? <JobActivity key={trackedId} id={trackedId} onSnapshot={pollJob} visible={isTabVisible}
          expanded={expandedJob===trackedId} onToggleExpand={handleToggleExpand}
          onRetry={async id=>{await handleRetry(id); queryClient.invalidateQueries({queryKey:['jobs']}); queryClient.invalidateQueries({queryKey:['job-activity',id]})}}
          onDelete={handleDelete} onCancel={handleCancel} isCancelling={!!cancellingIds[trackedId]}/>
          : <>
        {!isLoadingJobs && <TopStatsRow jobs={visibleJobs}/>}
        {loadError && <p role="alert">Could not load uploads. <button className="underline" onClick={()=>setReload(n=>n+1)}>Retry</button></p>}
        {isLoadingJobs ? (
          <div className="space-y-3">
            {Array.from({ length: 3 }).map((_, i) => (
              <div key={i} className="card h-20 animate-pulse">
                <div className="h-4 w-1/3 bg-[color:color-mix(in_srgb,var(--foreground)_10%,transparent)] rounded mb-3" />
                <div className="h-3 w-2/3 bg-[color:color-mix(in_srgb,var(--foreground)_10%,transparent)] rounded" />
              </div>
            ))}
          </div>
        ) : loadError && !jobs.length ? null : jobs.length === 0 ? (
          <div className="card text-center py-16">
            <UploadIcon className="h-16 w-16 text-[var(--foreground-muted)] mx-auto mb-4" />
            <h3 className="text-lg font-medium text-[var(--foreground)] mb-2">No uploads yet</h3>
            <p className="text-[var(--foreground-muted)]">Upload a CSV or Excel file above to start bulk verification</p>
          </div>
        ) : visibleJobs.length === 0 ? (
          <div className="card text-center py-12">
            <p className="text-[var(--foreground-muted)]">
              {hasActiveFilters ? 'No uploads match your filters' : 'No uploads in this date range'}
            </p>
          </div>
        ) : (
          <>
            <div className="card !p-0">
              {paginatedJobs.map((job,index) => (
                <JobCard serial={(page-1)*pageSize+index+1}
                  key={job.job_id}
                  job={job}
                  onTrack={setSearch}
                  expanded={expandedJob === job.job_id}
                  onToggleExpand={handleToggleExpand}
                  onRetry={handleRetry}
                  onDelete={handleDelete}
                  onCancel={handleCancel}
                  isCancelling={!!cancellingIds[job.job_id]}
                />
              ))}
            </div>

            <div className="card !p-0">
              <HistoryPagination
                page={page}
                pageSize={pageSize}
                total={visibleJobs.length}
                onPageChange={setPage}
                onPageSizeChange={(size) => { setPageSize(size); setPage(1); }}
                sizeOptions={PAGE_SIZE_OPTIONS}
              />
            </div>
          </>
        )}
        </>}
      </section>
    </div>
  );
}
