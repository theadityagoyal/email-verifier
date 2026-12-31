export const HISTORY_BATCH = 50

export const normalizeJobsList = (data) => {
  if (Array.isArray(data)) return data;
  if (data && Array.isArray(data.jobs)) return data.jobs;
  if (data && Array.isArray(data.results)) return data.results;
  if (data && Array.isArray(data.items)) return data.items;
  console.warn('Unexpected upload history response');
  return [];
};

const ACTIVE = new Set(['pending', 'processing'])
const FINISHED = new Set(['completed', 'failed', 'cancelled'])

export const active = job => ACTIVE.has(job.status)
export const finished = job => FINISHED.has(job.status)

// A failed page must not make healthy jobs on other pages look disconnected.
export async function pollBatches(ids, list, signal, apply) {
  for (let start = 0; start < ids.length && !signal.aborted; start += 40) {
    const page = ids.slice(start, start + 40)
    let latest
    try {
      const data = await list({ ids: page.join(','), size: page.length }, signal)
      if (![data, data?.jobs, data?.results, data?.items].some(Array.isArray)) {
        throw new Error('Invalid status response')
      }
      latest = normalizeJobsList(data)
    } catch (error) {
      if (!signal.aborted) apply(page, [], error)
      continue
    }
    if (!signal.aborted) apply(page, latest)
  }
}
