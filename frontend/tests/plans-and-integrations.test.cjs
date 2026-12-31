const { test } = require('node:test')
const assert = require('node:assert/strict')
const { createElement: h } = require('react')
const { renderToStaticMarkup } = require('react-dom/server')
const { StaticRouter } = require('react-router-dom')

test('plans-and-integrations renders workspace data and empty states', async () => {
  const { createServer } = await import('vite')
  const { QueryClient, QueryClientProvider } = await import('@tanstack/react-query')
  const server = await createServer({configLoader:"native",envFile:false,optimizeDeps:{noDiscovery:true,include:[]},server:{middlewareMode:true,ws:false,hmr:false,watch:null},appType:'custom'})
  const client = new QueryClient()
  try {
    const render = child=>renderToStaticMarkup(h(StaticRouter,{location:'/domains'},
      h(QueryClientProvider,{client},child)))
    const {contactCSV} = await server.ssrLoadModule('/src/components/pages/ContactImport.jsx')
    const {PlanUsage}=await server.ssrLoadModule('/src/components/pages/PlanUsage.jsx')
    const {PlanForm, Integrations}=await server.ssrLoadModule('/src/pages/ToolsPage.jsx')
    const samplePlan={name:'Standard',active:true,credits:null,expires_at:'2025-01-01T20:00:00Z',
      usage:{'verification.requested':123,'upload.accepted':2000,'crm.verification':3,'recheck.requested':4,other:2}}
    const usagePage=render(h(PlanUsage,{plan:samplePlan}))
    assert.match(usagePage,/Expired.*Unlimited.*2,132.*Bulk uploads.*2,000.*Single checks.*123.*Scheduled checks.*4.*CRM checks.*3.*Other checks.*2/)
    assert.match(render(h(PlanUsage,{plan:{...samplePlan,expires_at:null,credits:0,usage:{}}})),/Active.*add credits.*No credits used/)
    assert.match(render(h(PlanForm,{org:'demo',plan:samplePlan})),/disabled="".*2025-01-02/)
    client.setQueryData(['tools','sync-status'],{})
    client.setQueryData(['tools','management'],{configured:false,webhook:false})
    const integrations=render(h(Integrations))
    assert.match(integrations,/sheets.gs.*signup-widget.js.*No CRM connected.*href="\/bulk"/)
    assert.doesNotMatch(integrations,/Webhook notifications|Read first page/)
    client.setQueryData(['tools','sync-status'],{hubspot:{mode:'off',field:'email'}})
    assert.match(render(h(Integrations)),/HubSpot.*Read first page/)
    const {DailyUsage}=await server.ssrLoadModule('/src/pages/ApiKeysPage.jsx')
    assert.match(render(h(DailyUsage,{rows:[{date:'Dec 2',verify:10,bulk:2}]})),/Dec 2.*width:100%.*width:20%/)
    assert.equal(contactCSV([{id:'=2+2',email:'a@example.org'}]),'Contact ID,Email\r\n"\'=2+2","a@example.org"')
  } finally {
    client.clear()
    await server.close()
  }
})
