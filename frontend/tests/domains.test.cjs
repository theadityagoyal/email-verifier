const { test } = require('node:test')
const assert = require('node:assert/strict')
const { createElement: h } = require('react')
const { renderToStaticMarkup } = require('react-dom/server')
const { StaticRouter } = require('react-router-dom/server')

test('domain and email reports render scoped counts, reasons and exact address links', async () => {
  const { createServer } = await import('vite')
  const { QueryClient, QueryClientProvider } = await import('@tanstack/react-query')
  const server = await createServer({optimizeDeps:{noDiscovery:true,include:[]},server:{middlewareMode:true,hmr:false,watch:null},appType:'custom'})
  const client = new QueryClient()
  try {
    const {Assessment} = await server.ssrLoadModule('/src/components/pages/DeliveryHistory.jsx')
    const {reasonLabel, guidance, resolveCheckStatus} = await server.ssrLoadModule('/src/components/verify/statusConfig.js')
    const {getStatusBucket} = await server.ssrLoadModule('/src/utils/statusBucket.js')
    for (const [status,flags,expected] of [
      ['processing',{disposable:true},'processing'], ['error',{disposable:true},'error'],
      ['uncertain',{},'unknown'], ['verified',{catch_all:true},'risky'],
      ['verified',{role_based:true},'safe'], ['verified',{disposable:true},'unsafe'],
      ['unconfirmed',{},'risky'], ['invalid',{},'unsafe'],
    ]) assert.equal(getStatusBucket({status,...flags}),expected)
    const outage = {status:'uncertain',syntax_valid:true,reason_code:'DNS_UNAVAILABLE',mx_found:null,score:null}
    assert.equal(reasonLabel(outage), 'DNS lookup unavailable')
    assert.match(guidance(outage), /Retry later/)
    assert.equal(resolveCheckStatus('smtp',outage).label,'Unconfirmed')
    const renderAssessment = assessment => renderToStaticMarkup(h(Assessment,{row:{assessment}}))
    assert.match(renderAssessment({action:'hold',delivery_score:0,reasons:['complaint']}),/Hold sending/)
    assert.match(renderAssessment({action:'confirm',delivery_score:50,reasons:['catch_all_unconfirmed']}),/Accept-all/)
    assert.doesNotMatch(renderAssessment({action:'retry_later',delivery_score:null,reasons:['dns_unavailable']}),/100/)
    const {calculateJobStats, summarizeJobs, matchesDateFilter, compareUploadNames} = await server.ssrLoadModule('/src/utils/jobUtils.js')
    const {previewUploadFile} = await server.ssrLoadModule('/src/utils/csvPreview.js')
    const {default:JobCard} = await server.ssrLoadModule('/src/components/bulk/JobCard.jsx')
    const {default:UploadZone} = await server.ssrLoadModule('/src/components/bulk/UploadZone.jsx')
    const list=[{job_id:'demo',file_name:'demo.csv',status:'processing',total:100,processed:8,verified:7,risky:1,reused_results:6,newly_verified:2},
                {total:2,processed:2,verified:2,reused_results:0,newly_verified:2}]
    assert.equal(calculateJobStats(list[0]).progress,8)
    assert.equal(calculateJobStats(list[0]).rate,75)
    assert.equal(summarizeJobs(list).rate,60)
    assert.equal(summarizeJobs([]).rate,null)
    assert.equal(matchesDateFilter({created_at:'2026-12-22T18:30:00'},'today',Date.parse('2026-12-23T05:00:00Z')),true)
    assert.equal(matchesDateFilter({created_at:'2026-12-16T18:29:59'},'last7',Date.parse('2026-12-23T05:00:00Z')),false)
    const preview=await previewUploadFile({name:'demo.csv',size:100,text:async()=>'name,email\n"One, Two",a@example.com\ntwo,A@example.com\nthree,invalid'})
    assert.deepEqual(preview,{supported:true,emailColumn:'email',unique:1,duplicates:1,skipped:1})
    const csv = text=>previewUploadFile({name:'input.csv',size:text.length,text:async()=>text})
    const {domainSuggestion} = await server.ssrLoadModule('/src/utils/domainSuggestion.js')
    assert.equal(domainSuggestion(' Sam+sales@GMIAL.COM ').email,'Sam+sales@gmail.com')
    for (const address of ['a@gmail.com','a@example.org','a@company.gamil.com','a@@gmial.com','a@x.com,b@gamil.com']) {
      assert.equal(domainSuggestion(address),null)
    }
    const {default:Suggestion} = await server.ssrLoadModule('/src/components/verify/DomainSuggestion.jsx')
    assert.match(renderToStaticMarkup(h(Suggestion,{email:'a@gamil.com',onUse:()=>{}})),/a@gmail.com.*type="button".*Use suggestion/)
    const typoPreview = await csv('email\na@gamil.com\nA@GAMIL.COM\nb@gamil.com\nc@outlok.com\nd@gmail.com')
    assert.deepEqual(typoPreview.typos,[{source:'gamil.com',target:'gmail.com',count:2},{source:'outlok.com',target:'outlook.com',count:1}])
    assert.equal(typoPreview.unique,4)
    const typoHtml=renderToStaticMarkup(h(UploadZone,{selectedFile:{name:'demo.csv',size:100},preview:typoPreview}))
    assert.match(typoHtml,/Possible domain typos.*3 unique entries/)
    assert.doesNotMatch(typoHtml,/a@gamil.com/)
    const contacts = await csv('Mailing Address,Work Email,Reply @ HQ\nDelhi,a@example.org,yes')
    assert.equal(contacts.emailColumn,'Work Email')
    assert.equal(contacts.unique,1)
    assert.match((await csv('a@example.org\nb@example.org')).problem,/header/)
    const metadata = await csv('Email Status,Work Email\nActive,a@example.org')
    assert.equal(metadata.emailColumn,'Work Email')
    assert.equal((await csv('   \nName,Email\nAna,a@example.org')).unique,1)
    assert.match((await csv('Name,Email\nAna,a@example.org,cc@example.org')).problem,/extra columns/)
    const sparse = await csv('Name,Contact\n'+'Ana,\n'.repeat(45)+'Ben,b@example.org\n')
    assert.deepEqual([sparse.emailColumn,sparse.unique,sparse.skipped],['Contact',1,45])
    const aliases = await csv('Email\na@bücher.de\na@xn--bcher-kva.de\nb@bücher.de')
    assert.equal(aliases.unique,2)
    assert.equal(aliases.duplicates,1)
    assert.match(renderToStaticMarkup(h(StaticRouter,null,h(QueryClientProvider,{client},h(JobCard,{job:list[0],expanded:true})))),/75.0% cache hit rate/)
    assert.match(renderToStaticMarkup(h(UploadZone,{selectedFile:{name:'demo.csv',size:100},preview})),/Start verification/)
    const {default:Page} = await server.ssrLoadModule('/src/pages/DomainsPage.jsx')
    const {default:Panel} = await server.ssrLoadModule('/src/components/pages/DomainPanel.jsx')
    const row = {domain:'example.test', total_emails:10, safe_count:6, risky_count:1, unsafe_count:3,
      error_count:0, processing_count:0, risk_percent:40, mx_status:'Unknown', classified:10, verdict:'High Risk'}
    client.setQueryData(['domains','report',{sort_by:'priority',sort_order:'desc'},1,20],
      {items:[row],total:1,pages:1,overview:{high:[1,4],old:[1,2]}})
    const render = child=>renderToStaticMarkup(h(StaticRouter,{location:'/domains'},
      h(QueryClientProvider,{client},child)))
    const {contactCSV} = await server.ssrLoadModule('/src/components/pages/ContactImport.jsx')
    assert.equal(contactCSV([{id:'=2+2',email:'a@example.org'}]),'Contact ID,Email\r\n"\'=2+2","a@example.org"')
    const {Providers,Suppressions,Reports}=await server.ssrLoadModule('/src/components/pages/QualityTools.jsx')
    client.setQueryData(['tools','providers'],[{provider:'Google',addresses:15,safe:10,unknown:5,limited:3,cooldown:2,capacity:1}])
    assert.match(render(h(Providers)),/Google.*15.*10.*5/)
    assert.match(render(h(Suppressions,{admin:true})),/Add suppression/)
    assert.doesNotMatch(render(h(Suppressions,{admin:false})),/Add suppression/)
    client.setQueryData(['tools','quality?job_id=demo'],{name:'demo.csv',total:10,counts:{safe:8},safe_share:80,coverage:90})
    assert.match(render(h(Reports,{initial:'demo'})),/80%.*90%/)
    const multi = await previewUploadFile({name:'test.csv',size:60,text:async()=>'Email\na@example.org;b@example.org'})
    assert.equal(multi.multiple,1)
    assert.ok(compareUploadNames({file_name:'A2.csv'},{file_name:'a10.csv'})<0)
    assert.equal(summarizeJobs([{retry_pending:3},{retry_pending:2}]).pending,5)
    const {default:Filters} = await server.ssrLoadModule('/src/components/pages/EmailFilters.jsx')
    const filterHtml=render(h(Filters,{filters:{status:'safe'},sort:{sort_by:'created_at',sort_order:'desc'},search:''}))
    assert.match(filterHtml,/All results/)
    assert.match(filterHtml,/value="safe" selected=""/)
    const {default:Help} = await server.ssrLoadModule('/src/components/layout/HelpMenu.jsx')
    assert.match(render(h(Help)),/emails[?]status=safe/)
    const {default:Guide} = await server.ssrLoadModule('/src/components/layout/HelpGuide.jsx')
    const {buildGuides,searchGuides} = await server.ssrLoadModule('/src/components/layout/helpContent.js')
    const memberGuides = buildGuides(false)
    const {reasons} = await server.ssrLoadModule('/src/components/pages/EmailInsights.jsx')
    const primary = memberGuides.find(g=>g.title==='Primary reason')
    assert.deepEqual(primary.entries.map(([title])=>title),['All reasons',...Object.values(reasons)])
    for (const [title, explanation, example] of primary.entries) {
      assert.ok(explanation && example, title)
      assert.equal(searchGuides(memberGuides,title)[0].entries[0][0], title)
    }
    assert.match(render(h(Guide)),/Risk level/)
    assert.doesNotMatch(render(h(Guide)),/API Keys/)
    assert.match(render(h(Guide,{admin:true})),/API Keys/)
    for (const guide of buildGuides(true).filter(g=>g.path)) {
      const html = renderToStaticMarkup(h(StaticRouter,{location:guide.path},h(Guide,{admin:true})))
      assert.match(html,/Example/)
      assert.ok(html.includes(guide.entries[0][0]))
    }
    for (const result of ['Safe','Risky','Unknown','Unsafe','Processing']) {
      assert.equal(searchGuides(memberGuides,result)[0].entries[0][0],result)
    }
    assert.equal(searchGuides(memberGuides,'SMTP_RECIPIENT_LIMIT')[0].entries[0][0],'Recipient limit reached')
    assert.equal(searchGuides(memberGuides,'team members').length,0)
    assert.equal(searchGuides(memberGuides,'zzzzzz').length,0)
    const {KeyMetrics} = await server.ssrLoadModule('/src/pages/ApiKeysPage.jsx')
    assert.match(render(h(KeyMetrics,{keys:[{is_active:true,total_calls:9},{total_calls:4}]})),/>13</)
    const {WorkspaceSettings} = await server.ssrLoadModule('/src/pages/SettingsPage.jsx')
    const settings=role=>render(h(WorkspaceSettings,{user:{role,organization:'demo'},dark:false}))
    assert.doesNotMatch(settings('member'),/Manage API keys|Team members|SMTP health/)
    assert.match(settings('admin'),/Manage API keys/)
    const {default:DeleteUploadDialog} = await server.ssrLoadModule('/src/components/bulk/DeleteUploadDialog.jsx')
    const deletion = render(h(DeleteUploadDialog,{fileName:'Leads & sales.csv',createdAt:'2026-12-25T12:00:00Z'}))
    assert.match(deletion, /<dialog .*aria-labelledby=.*aria-describedby=/)
    assert.match(deletion, /Leads &amp; sales.csv/)
    assert.match(deletion, /Uploaded .*2026.*IST/)
    assert.match(deletion, /Addresses shared with other uploads will be kept/)
    assert.match(deletion, /Cancel<\/button>.*Delete upload<\/button>/)
    const {default:ActionDialog} = await server.ssrLoadModule('/src/components/ui/ActionDialog.jsx')
    const domainsDialog = render(h(ActionDialog,{title:'Delete 1 domain?', subject:'example.org',
      detail:'176,841 emails currently listed', actionLabel:'Delete domain'}))
    assert.match(domainsDialog,/example.org.*176,841 emails currently listed/)
    assert.match(domainsDialog,/type="button"[^>]*>Cancel.*type="submit".*Delete domain/)
    const viewDialog = render(h(ActionDialog,{title:'Save domain view',inputLabel:'View name',actionLabel:'Save view'}))
    assert.match(viewDialog,/View name<input.*Save view/)
    const card=render(h(JobCard,{serial:11,job:{...list[0],job_id:'qa',status:'completed',retry_pending:2,retry_due:1,error_count:1}}))
    assert.match(card,/#11/)
    assert.match(card,/First pass complete/)
    assert.match(card,/2 retries pending/)
    assert.match(card,/Latest results/)
    const splitUI=render(h(UploadZone,{selectedFile:{name:'demo.csv',size:100},preview:{...multi,inspected:true,splittable:1,expandedUnique:2,expandedDuplicates:0,examples:[{row:2,addresses:2}],review:[]},split:true,onSplit:()=>{}}))
    assert.match(splitUI,/2 unique entries/)
    assert.match(splitUI,/Row 2 gives 2 addresses/)
    const {RetrySummary}=await server.ssrLoadModule('/src/components/bulk/RetryProgress.jsx')
    const queue={pending:10,finished:5,exhausted:1,superseded:0,recent_finished:5,minimum_seconds:60,
      providers:[{provider:'Google',pending:10,due:10,cooling:10,eligible:0,next_seconds:180}]}
    const retries=render(h(RetrySummary,{data:queue}))
    assert.match(retries,/5 of 15 finished/)
    assert.match(retries,/Finish time uncertain/)
    assert.match(retries,/Google/)
    assert.match(retries,/Retry details/)
    assert.doesNotMatch(retries,/<details[^>]* open/)
    assert.match(retries,/aria-valuenow="5"/)
    assert.doesNotMatch(card,/oldest overdue|cache hit rate|Choose latest or original/)
    assert.match(card,/First pass results/)
    assert.match(retries,/3 min/)
    assert.match(render(h(RetrySummary,{data:{...queue,eta_seconds:900,providers:[]}})),/current pace.*15 min/)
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
    assert.match(dashboard,/33.4% of classified/)
    assert.match(dashboard,/35<\/strong> added/)
    const {default:Verify,VerificationReport}=await server.ssrLoadModule('/src/pages/VerifyEmailPage.jsx')
    const verified={email:'name@example.test',domain:'example.test',status:'deliverable',score:100,syntax_valid:true,domain_exists:true,mx_found:true,smtp_valid:true,sub_status:'mailbox_confirmed',verified_at:'2026-12-01T10:00:00'}
    client.setQueryData(['recent-verifications'],[verified])
    const start=render(h(Verify))
    assert.match(start,/Run a fresh check/)
    assert.match(start,/name@example.test/)
    const report=patch=>render(h(VerificationReport,{row:{...verified,...patch}}))
    client.setQueryData(['domain-age',verified.domain],{registered_on:null,domain_age_days:null})
    assert.match(report({}),/Domain age.*Unavailable/)
    client.setQueryData(['domain-age',verified.domain],{registered_domain:verified.domain,registered_on:'2026-01-01',domain_age_days:0})
    assert.match(report({}),/0 days.*example.test registered on 1 Jan 2026/)
    const limited = report({status:'uncertain',smtp_valid:null,score:null,reason_code:'SMTP_RATE_LIMITED',
      sub_status:'smtp_rate_limited',assessment:{action:'retry_later',reasons:['rate_limited']},
      smtp_diagnostics:{provider:'Google',reason:'rate_cooldown',stage:'queue',replies:[],retry_after_epoch:Date.now()/1000+600}})
    assert.match(limited,/without contacting the mail server/)
    assert.match(limited,/Estimated retry in.*IST/)
    assert.match(limited,/emails\?reason=rate_limited/)
    assert.match(limited,/Mailbox verification delayed/)
    assert.match(report({status:'uncertain',smtp_diagnostics:{reason:'local_capacity'}}),/service was at capacity/)
    assert.match(report({}),/Safe/)
    assert.match(report({role_based:true}),/Safe/)
    assert.match(report({role_based:true}),/shared inbox/)
    const unknown = report({status:'uncertain',score:null,sub_status:'smtp_inconclusive',smtp_valid:null,
      smtp_diagnostics:{provider:'Microsoft 365',replies:[{stage:'target',code:250},{stage:'control_a',code:550,enhanced:'5.7.1'}]}})
    assert.match(unknown,/Unknown/)
    assert.match(unknown,/Microsoft 365/)
    assert.match(unknown,/Unscored/)
    const pause = {reason:'provider_paused', remaining_seconds:600, provider:'Microsoft 365'}
    assert.match(report({verified_at:new Date().toISOString(),smtp_diagnostics:pause}), /Estimated retry in/)
    assert.match(report({verified_at:'2020-01-01T00:00:00',smtp_diagnostics:pause}), /recorded pause has elapsed/)
    const failed=report({status:'uncertain',score:null,sub_status:'smtp_inconclusive',smtp_valid:null,
      smtp_diagnostics:{provider:'Proton Mail',reason:'disconnected',replies:[],
        attempts:[{mx_index:0,attempt:1,stage:'connect',reason:'disconnected',elapsed_ms:2010}]}})
    assert.match(failed,/Connection closed/)
    assert.match(failed,/2010 ms/)
    assert.match(report({status:'unconfirmed',score:70,catch_all:true,smtp_valid:null,sub_status:'catch_all_masked'}),/both test addresses/)
    assert.match(report({delivery_history:{latest:'hard_bounce'}}),/Pause sending/)
    assert.match(report({catch_all:true,delivery_history:{latest:'delivered'}}),/Previously delivered/)
    for(const [trace,expected] of [
      [{reason:'checks_paused'}, /Mailbox checks paused/],
      [{reason:'provider_paused'}, /Provider checks paused/],
      [{policy_detail:'spamhaus'}, /Server IP blocked by Spamhaus/]
    ]) assert.match(report({status:'uncertain',score:null,sub_status:'smtp_blocked',smtp_valid:null,
      smtp_diagnostics:{provider:'Microsoft 365',replies:[],...trace}}),expected)
    const gateway = report({status:'uncertain',score:null,sub_status:'smtp_gateway_accepted',smtp_valid:null,
      smtp_diagnostics:{gateway:true,provider:'Amazon SES',replies:[{stage:'target',code:250}]}})
    assert.match(gateway,/Gateway accepted recipient/)
    assert.match(gateway,/Mail gateway/)
    assert.doesNotMatch(gateway,/catch-all check was inconclusive|\/100/)
    assert.match(report({status:'uncertain',score:null,sub_status:'smtp_mailbox_disabled',smtp_valid:null}),/Mailbox inactive or disabled/)
    assert.match(report({status:'uncertain',score:null,sub_status:'smtp_inconclusive',smtp_valid:null,
      smtp_diagnostics:{provider:'Yahoo',replies:[{stage:'target',code:250},{stage:'control_a',code:554,signal:'blocked'}]}}),/policy blocked/)
    for (const sub_status of ['smtp_inconclusive','smtp_recipient_limit']) {
      const limited = report({status:'uncertain',score:null,sub_status,smtp_valid:null,
        smtp_diagnostics:{provider:'Microsoft 365',replies:[{stage:'target',code:250},{stage:'control_a',code:452,enhanced:'4.5.3'}]}})
      assert.match(limited,/Recipient limit reached/)
      assert.match(limited,/accepted this recipient but temporarily limited/)
      assert.doesNotMatch(limited,/Mailbox full|\/100/)
    }
    assert.match(unknown,/catch-all check was inconclusive/)
    assert.doesNotMatch(unknown,/\/100|Unknown Error/)
    assert.match(report({score:0,status:'invalid',syntax_valid:false,sub_status:'syntax_invalid'}),/>0<\/strong>/)
    assert.match(report({dns_reused:true}),/Reused saved DNS/)
    assert.doesNotMatch(report({status:'error'}),/Verification checks|\/100/)
    assert.equal(resolveCheckStatus('spf',verified).label,'Unconfirmed')
    assert.equal(resolveCheckStatus('smtp',{...verified,disposable:true}).label,'Skipped')
    assert.equal(resolveCheckStatus('catch_all',{...verified,sub_status:'smtp_timeout',catch_all:false}).label,'Unconfirmed')
    assert.equal(resolveCheckStatus('smtp',{...verified,catch_all:true}).label,'Unconfirmed')
    const {default:Emails} = await server.ssrLoadModule('/src/pages/EmailListPage.jsx')
    const {shares,totalOf} = await server.ssrLoadModule('/src/components/pages/EmailInsights.jsx')
    assert.deepEqual(shares({safe:0,risky:0,unsafe:0,error:2}),{})
    assert.deepEqual(shares({safe:1,risky:1,unsafe:1,error:4}),{safe:33.4,risky:33.3,unsafe:33.3})
    assert.deepEqual(shares({safe:72658,risky:134453,unsafe:21490}),{safe:31.8,risky:58.8,unsafe:9.4})
    assert.equal(totalOf({safe:6,risky:2,unsafe:2,processing:2,error:1}),13)
    const {ActivitySummary}=await server.ssrLoadModule('/src/components/bulk/JobActivity.jsx')
    const live=renderToStaticMarkup(h(ActivitySummary,{data:{
      job:{status:'processing',total:144,processed:143},seconds_since_update:65,
      running:[{email:'a@example.test',stage:'Checking DNS',stage_seconds:34,elapsed_seconds:38}]
    }}))
    assert.match(live,/1 remaining/)
    assert.match(live,/Checking DNS/)
    assert.match(live,/1m 5s ago/)
    const email = {mail_provider:'Microsoft 365',provider_source:'mx',delivery_history:{latest:'hard_bounce'},score:0,email:'user@example.test',domain:'example.test',status:'risky',sub_status:'catch_all_masked'}
    client.setQueryData(['jobs','selected','demo'],list[0])
    const criteria = {job_id:'demo',domain:'example.test',domain_exact:'1'}
    client.setQueryData(['emails','insights',criteria],{
      counts:{safe:6,risky:2,unsafe:2,processing:2,error:1},reasons:{risky:{catch_all:2}},
    })
    client.setQueryData(['emails','rows',{...criteria,status:'risky',sort_by:'created_at',sort_order:'desc'},1,20],[email])
    const results = renderToStaticMarkup(h(StaticRouter,{location:'/emails?job_id=demo&status=risky&domain=example.test&domain_exact=1'},
      h(QueryClientProvider,{client},h(Emails))))
    assert.match(results,/60.0%/)
    assert.match(results,/Recently verified/)
    assert.match(results,/Provider Microsoft 365/)
    assert.match(results,/Hard bounce/)
    assert.match(results,/Delivery by provider/)
    assert.match(results,/Highest score/)
    assert.match(results,/0 out of 100/)
    assert.doesNotMatch(results,/Descending/)
    assert.match(results,/2 matching addresses/)
    assert.match(results,/Catch-all \(2\)/)
    assert.match(results,/user@example.test/)
    assert.match(results,/Exact domain example.test/)
    assert.doesNotMatch(results,/mailto:/)
    assert.match(results,/demo.csv/)
    assert.match(results,/domains\?job_id=demo/)
    client.setQueryData(['domains','report',{job_id:'demo',sort_by:'priority',sort_order:'desc'},1,20],
      {items:[row],total:1,pages:1,overview:{high:[1,4],old:[1,2]}})
    const scoped=renderToStaticMarkup(h(StaticRouter,{location:'/domains?job_id=demo'},
      h(QueryClientProvider,{client},h(Page))))
    assert.match(scoped,/demo.csv/)
    assert.match(scoped,/domain_exact=1&amp;job_id=demo&amp;status=unsafe/)
    assert.doesNotMatch(scoped,/Select this page/)
    const table = render(h(Page))
    assert.match(table,/4 risky or unsafe/)
    assert.match(table,/Checks over 90 days old/)
    assert.match(table,/2 emails to recheck/)
    const {refreshAfterDelete}=await server.ssrLoadModule('/src/utils/refreshAfterDelete.js')
    const staleClient=new QueryClient()
    for (const key of ['jobs','job-activity','emails','domains','recent-verifications','notifications-list','dashboard-stats','domain-details','members'])
      staleClient.setQueryData([key,'example'],[1])
    await refreshAfterDelete(staleClient,'job')
    assert.deepEqual(staleClient.getQueryCache().getAll().map(q=>q.queryKey[0]),['members'])
    staleClient.clear()
    assert.match(table,/domain=example.test&amp;domain_exact=1&amp;status=unsafe/)
    assert.match(table,/High 40%/)
    client.setQueryData(['domain-details',row.domain],{dns:null,mx:null,reasons:[],
      windows:{recent:{safe:6,risky:1,unsafe:3},previous:{safe:0,risky:0,unsafe:0}}})
    const panel = render(h(Panel,{row}))
    assert.match(panel,/SPF .* Unknown/)
    assert.match(panel,/40% of 10 results/)
    assert.match(panel,/No results/)
  } finally {
    client.clear()
    await server.close()
  }
})
