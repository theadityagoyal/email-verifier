const test = require('node:test')
const assert = require('node:assert/strict')
const {PDFDocument} = require('pdf-lib')
const {reportCsv,reportPdf,recommendations} = require('../src/utils/qualityReport.js')
const {providerState} = require('../src/utils/providerState.js')

const upload = {name:'=test, हिंदी.csv',total:10,counts:{safe:6,unknown:4},
  quality_score:50,safe_share:60,coverage:60,duplicates:2,suppressed:1,
  typos:2,hard_bounces:1,disposable:0,limited:3}

test('quality downloads contain report values and keep filenames out of CSV cells', async ()=>{
  const csv=reportCsv(upload)
  assert.match(csv,/List quality score \/ 100,50/)
  assert.match(csv,/Check pending retries for temporary limits,3/)
  assert.doesNotMatch(csv,/=test/)
  assert.equal(recommendations(upload).at(-1)[1],1)
  const doc=await PDFDocument.load(await reportPdf(upload))
  assert.equal(doc.getPageCount(),1)
})

test('Google Workspace shares Google limits and unavailable data stays unclassified',()=>{
  const health={providers:[{provider:'Google',remaining_seconds:61,reason:'rate_limited',slowdown:2}]}
  assert.equal(providerState('Google Workspace',health).label,'Cooldown 2 min')
  assert.equal(providerState('Yahoo',health).label,'No active limits')
  assert.equal(providerState('Yahoo').label,'Unavailable')
  assert.equal(providerState('Google',{paused:false,providers:null}).label,'Unavailable')
  assert.equal(providerState('Google',{paused:true,providers:null}).label,'Paused')
  assert.equal(providerState('Google',{paused:false,providers:[]}).label,'No active limits')
  health.providers[0].remaining_seconds=0
  assert.equal(providerState('Google',health).label,'Limited')
  assert.equal(providerState('Yahoo',{...health,paused:true}).label,'Paused')
})
