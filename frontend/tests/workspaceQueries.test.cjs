const test = require('node:test')
const assert = require('node:assert/strict')
const { workspaceQueries } = require('../src/services/workspaceQueries.js')

test('workspace and account transitions isolate provider metrics and keep prefix invalidation', async () => {
  const north = workspaceQueries(1)
  const south = workspaceQueries(2)
  const member = workspaceQueries(1)
  const key = ['emails', 'provider-metrics']
  north.setQueryData(key, 'north')
  assert.equal(south.getQueryData(key), undefined)
  assert.equal(member.getQueryData(key), undefined)
  assert.equal(await south.fetchQuery({queryKey:key, queryFn: async ()=>'south'}), 'south')
  assert.notEqual(north.getQueryCache().getAll()[0].queryHash, south.getQueryCache().getAll()[0].queryHash)
  await north.invalidateQueries({queryKey:['emails']})
  assert.equal(north.getQueryState(key).isInvalidated, true)
  assert.equal(south.getQueryState(key).isInvalidated, false)
  north.clear()
  assert.equal(north.getQueryData(key), undefined)
  south.clear()
})

test('discarded in-flight response cannot refill a cleared session', async () => {
  const client = workspaceQueries(1)
  let resolve
  const key = ['emails', 'rows']
  const pending = client.fetchQuery({queryKey:key, queryFn:()=>new Promise(r=>{resolve=r})})
  client.clear()
  resolve('old')
  await assert.rejects(pending)
  assert.equal(client.getQueryData(key), undefined)
})
