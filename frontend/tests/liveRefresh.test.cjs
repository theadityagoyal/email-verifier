const test = require('node:test')
const assert = require('node:assert/strict')
const {QueryClient, QueryObserver} = require('@tanstack/react-query')

test('status cadence and elapsed time use no per-view network timers', async()=>{
  const {refreshInterval,remaining,changedScopes} = await import('../src/utils/liveRefresh.js')
  assert.deepEqual([{}, {cooling:true}, {pending:true}, {active:true,pending:true}].map(refreshInterval),
    [60000,15000,15000,5000])
  assert.deepEqual([remaining(1140,60),remaining(2,8),remaining(null,10)],[1080,0,null])
  assert.deepEqual([...changedScopes({health:[['Google',1]],jobs:1},{health:[['Google',1]],jobs:2})],['jobs'])
})

test('an unchanged poll is cheap and only changed scopes refetch', async()=>{
  const {refreshChanged, uploadChanged} = await import('../src/utils/liveRefresh.js')
  const client = new QueryClient()
  const calls=[]
  const keys=[['jobs','initial'],['jobs','retries','id'],['job-activity','id'],['emails','rows'],
    ['dashboard-stats','overview'],['admin-api-key-usage','key'],['admin-api-keys'],['workspace-live']]
  const stops=keys.map(queryKey=>{
    const query=new QueryObserver(client,{queryKey,staleTime:Infinity,initialData:1,
      queryFn:async()=>{calls.push(queryKey[0]);return 2}})
    return query.subscribe(()=>{})
  })
  await refreshChanged(client,new Set())
  assert.deepEqual(calls,[])
  await refreshChanged(client,new Set(['retries']))
  assert.deepEqual(calls.splice(0),['jobs','jobs'])
  await refreshChanged(client,new Set(['results']))
  assert.deepEqual(calls.splice(0),['emails','dashboard-stats'])
  await refreshChanged(client,new Set(['usage']))
  assert.deepEqual(calls.splice(0),['admin-api-key-usage','admin-api-keys'])
  await uploadChanged(client)
  assert.deepEqual(calls,['jobs','jobs','job-activity','emails','dashboard-stats','workspace-live'])
  stops.forEach(stop=>stop())
  client.clear()
})

test('coalesce commits during a slow fetch and retain data on refresh error',async()=>{
  const {refreshChanged}=await import('../src/utils/liveRefresh.js')
  const client=new QueryClient()
  let complete, calls=0
  const observer=new QueryObserver(client,{queryKey:['emails','rows'],retry:false,queryFn:async()=>{
    calls++
    if(calls===1)return new Promise(resolve=>{complete=resolve})
    if(calls===2)return 'new'
    throw new Error('offline')
  }})
  const stop=observer.subscribe(()=>{})
  const notify=()=>refreshChanged(client,new Set(['results']))
  const both=Promise.all([notify(),notify()])
  complete('old')
  await both
  await new Promise(resolve=>setImmediate(resolve))
  assert.equal(calls,2)
  assert.equal(observer.getCurrentResult().data,'new')
  await notify()
  assert.equal(observer.getCurrentResult().isRefetchError,true)
  assert.equal(observer.getCurrentResult().data,'new')
  stop()
  client.clear()
})
