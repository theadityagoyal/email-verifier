const test = require('node:test')
const assert = require('node:assert/strict')

test('polling respects the API cap and isolates failures', async () => {
  const {pollBatches} = await import('../src/utils/jobPolling.js')
  const ids = Array.from({ length: 81 }, (_, i) => String(i))
  const calls = [], responses = []
  await pollBatches(ids, async ({ids, size}) => {
    calls.push(size)
    if (calls.length === 2) throw new Error('offline')
    return {jobs: ids.split(',').map(job_id => ({job_id}))}
  }, new AbortController().signal, (keys, rows, error) => responses.push([keys[0], rows.length, error?.message]))
  assert.deepEqual(calls, [40,40,1])
  assert.deepEqual(responses, [['0',40,undefined], ['40',0,'offline'], ['80',1,undefined]])
})

test('navigation aborts pending polls and ignores stale snapshots', async () => {
  const {pollBatches} = await import('../src/utils/jobPolling.js')
  const controller = new AbortController()
  let calls = 0
  await pollBatches(Array(41).fill('id'), async () => {
    calls++
    controller.abort()
    return []
  }, controller.signal, () => assert.fail('stale update'))
  assert.equal(calls, 1)
})
