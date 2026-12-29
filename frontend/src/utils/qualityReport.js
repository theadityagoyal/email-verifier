export function reportMetrics(data) {
  const c = data.counts
  return {
    'List quality score / 100':data.quality_score, Addresses:data.total,
    'Safe share':data.safe_share+'%', Coverage:data.coverage+'%',
    Safe:c.safe||0, Risky:c.risky||0, Unsafe:c.unsafe||0, Unknown:c.unknown||0,
    Errors:c.error||0, 'Duplicates removed':data.duplicates, 'Currently suppressed':data.suppressed,
  }
}

export function recommendations(data) {
  return [
    ['Review possible domain typos',data.typos,''],
    ['Exclude disposable addresses',data.disposable,'disposable'],
    ['Check pending retries for temporary limits',data.limited,'rate_limited'],
    ['Review previous hard bounces',data.hard_bounces,null],
    ['Review permanent failures',data.counts.unsafe,'unsafe'],
    ['Investigate other inconclusive checks',Math.max(0,(data.counts.unknown||0)-data.limited),'unknown'],
    ['Recheck verification errors',data.counts.error,'error'],
  ].filter(([,count])=>count>0)
}

export const explanation = data => 'Quality score = '+(data.source==='current'?'current':'first-pass')+' Safe addresses without current blocks / all results x 100.'
const source = data => data.source==='current' ? 'CURRENT RESULTS ('+data.total+' of '+data.original+')' : 'FIRST PASS'
const note = 'Counts can overlap. Check current results and consent before sending.'

export function reportCsv(data) {
  const rows = [['Metric','Count or value'], ['Source',source(data)], ...Object.entries(reportMetrics(data)),
    ...recommendations(data).map(([label,count])=>[label,count]), [explanation(data),''],[note,'']]
  return rows.map(row=>row.join(',')).join('\r\n')+'\r\n'
}

export async function reportPdf(data) {
  const { PDFDocument, StandardFonts, rgb } = await import('pdf-lib')
  const doc = await PDFDocument.create()
  const page = doc.addPage([595,842])
  const bold = await doc.embedFont(StandardFonts.HelveticaBold)
  const violet = rgb(.33,.20,.73)
  const ink = rgb(.11,.15,.25)
  const draw = (text,x,y,size=11,heading=false)=>page.drawText(String(text),{
    x,y,size,color:heading?violet:ink,...(heading?{font:bold}:{}),
  })
  draw('EMAIL VERIFIER    /    '+source(data),42,786,10,true)
  draw('List quality report',42,746,26,true)
  draw(data.name.replace(/[^ -~]/g,'?').slice(0,72),42,720,9)
  let y=680
  function line(label,value) {
    page.drawLine({start:{x:42,y:y-8},end:{x:550,y:y-8},thickness:.5,color:rgb(.86,.87,.93)})
    draw(label,42,y)
    const number=String(value??0)
    draw(number,550-bold.widthOfTextAtSize(number,11),y,11,true)
    y-=26
  }
  Object.entries(reportMetrics(data)).forEach(([key,value])=>line(key,value))
  draw('Recommended actions',42,y-18,16,true)
  y-=50
  const actions=recommendations(data)
  if (!actions.length) draw('No flagged actions for this upload.',42,y)
  actions.forEach(([label,count])=>line(label,count))
  draw(explanation(data),42,84,10)
  draw(note,42,64,10)
  return doc.save()
}

export async function downloadReport(data,format) {
  const pdf=format==='pdf'
  const content=pdf?await reportPdf(data):reportCsv(data)
  const url=URL.createObjectURL(new Blob([content],{type:pdf?'application/pdf':'text/csv;charset=utf-8'}))
  const link=document.createElement('a')
  link.href=url
  link.download='quality-'+data.name.replace(/[^a-zA-Z0-9_-]/g,'_').slice(0,60)+'.'+format
  link.click()
  setTimeout(()=>URL.revokeObjectURL(url),30000)
}
