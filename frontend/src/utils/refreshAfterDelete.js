// Drop obsolete inactive pages before navigation can display them again.
// Cancel older responses before refetching the mounted lists.
export async function refreshAfterDelete(client, jobId) {
  const groups = new Set(['dashboard-stats', 'emails', 'domains', 'domain-details',
    'workspace-live', 'tools', 'verification-status', 'domains-overview', 'recent-verifications', 'jobs', 'job-activity'])
  if (jobId) groups.add('notifications-list')
  const predicate = q => groups.has(q.queryKey[0])
  await client.cancelQueries({predicate})
  client.removeQueries({predicate, type:'inactive'})
  await client.invalidateQueries({predicate})
}
