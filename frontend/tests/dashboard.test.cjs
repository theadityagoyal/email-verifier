const { test } = require('node:test')
const assert = require('node:assert/strict')
const { createElement: h } = require('react')
const { renderToStaticMarkup } = require('react-dom/server')
const { StaticRouter } = require('react-router-dom')

test('dashboard renders workspace data and empty states', async () => {
  const { createServer } = await import('vite')
  const { QueryClient, QueryClientProvider } = await import('@tanstack/react-query')
  const server = await createServer({configLoader:"native",envFile:false,optimizeDeps:{noDiscovery:true,include:[]},server:{middlewareMode:true,ws:false,hmr:false,watch:null},appType:'custom'})
  const client = new QueryClient()
  try {
    const render = child=>renderToStaticMarkup(h(StaticRouter,{location:'/domains'},
      h(QueryClientProvider,{client},child)))
    const {default:Dashboard}=await server.ssrLoadModule('/src/pages/DashboardPage.jsx')
    const {activityPeriods}=await server.ssrLoadModule('/src/components/charts/StackedBarChart.jsx')
    const dates=Array.from({length:365},(_,i)=>({
      date:new Date(Date.UTC(2026,0,1+i)).toISOString().slice(0,10),
      safe:1,risky:1,unsafe:1,processing:1,error:1,
    }))
    for (const [days,expected] of [[7,7],[30,30],[90,13],[365,12]]){
      const groups=activityPeriods(dates.slice(0,days))
      assert.equal(groups.length,expected)
      assert.equal(groups.reduce((n,g)=>n+g.total,0),days*5)
    }
    client.setQueryData(['dashboard-stats','overview'],{
      total:5,buckets:dates[0],flags:{role_based:1,disposable:1,catch_all:1},flagged:2,
      active_job:{job_id:'sample-id',file_name:'test.csv',processed:3,total:4},
    })
    client.setQueryData(['dashboard-stats','activity',7],dates.slice(0,7))
    const dashboard=render(h(Dashboard))
    assert.match(dashboard,/bulk\?job_id=sample-id/)
    assert.match(dashboard,/2 addresses flagged/)
    assert.match(dashboard,/Verification coverage/)
    assert.match(dashboard,/60.0% classified, 3 of 5/)
    assert.match(dashboard,/status=processing/)
    assert.match(dashboard,/status=error/)
    assert.match(dashboard,/Volume.*Result mix/)
    assert.match(dashboard,/flagged=disposable.*width:20%/)
    const {default:Coverage}=await server.ssrLoadModule('/src/components/charts/CoverageChart.jsx')
    assert.match(render(h(Coverage,{total:0})),/Verify an address/)
    const unknownOnly=render(h(Coverage,{total:4,buckets:{unknown:4},classified:0}))
    assert.match(unknownOnly,/0.0% classified, 0 of 4/)
    assert.match(unknownOnly,/status=unknown/)
    assert.doesNotMatch(unknownOnly,/NaN|Infinity|status=error/)
    assert.match(dashboard,/33.4% of classified/)
    assert.match(dashboard,/35<\/strong> added/)
  } finally {
    client.clear()
    await server.close()
  }
})
