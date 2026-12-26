// Install in a private standalone Apps Script project, not a shared sheet.
// Script properties: EV_URL (HTTPS origin), EV_KEY, SHEET_ID, TAB_NAME.
// Run syncVerification manually or with a time-driven trigger.
function syncVerification() {
  const lock = LockService.getScriptLock()
  if (!lock.tryLock(1000)) return
  try {
    const cfg = PropertiesService.getScriptProperties().getProperties()
    if (!/^https:\/\/[a-z0-9.-]+(:\d+)?\/?$/i.test(cfg.EV_URL) || !cfg.EV_KEY || !cfg.TAB_NAME || !cfg.SHEET_ID)
      throw new Error('Set EV_URL, EV_KEY, SHEET_ID and TAB_NAME in script properties.')
    const sheet = SpreadsheetApp.openById(cfg.SHEET_ID).getSheetByName(cfg.TAB_NAME)
    if (!sheet || sheet.getLastRow() < 2) throw new Error('Add a header and at least one contact.')
    const labels = ['EV Address','EV Result','EV Score','EV Reason','EV Action','EV Checked']
    const headers = sheet.getRange(1,1,1,sheet.getLastColumn()).getDisplayValues()[0].map(h=>h.trim())
    const emails = headers.map((h,i)=>h.toLowerCase()==='email'?i:-1).filter(i=>i>=0)
    if (emails.length !== 1) throw new Error('Use one column named Email.')
    const col = emails[0]+1
    let start = headers.indexOf(labels[0])+1
    if (!start && !headers.some(h=>labels.includes(h))) {
      start = headers.length+1
      const extra = headers.length+labels.length-sheet.getMaxColumns()
      if (extra>0) sheet.insertColumnsAfter(sheet.getMaxColumns(),extra)
      sheet.getRange(1,start,1,labels.length).setValues([labels])
    } else if (!start || !labels.every((v,i)=>headers[start-1+i]===v)) {
      throw new Error('Keep the EV output columns together and in their original order.')
    }
    const count = sheet.getLastRow()-1
    const input = sheet.getRange(2,col,count,1).getDisplayValues()
    const previous = sheet.getRange(2,start,count,2).getDisplayValues()
    const deadline = Date.now()+200000
    let sent = 0
    for (let i=0;i<count && sent<20 && Date.now()<deadline;i++) {
      const address = input[i][0].trim()
      if (!address || (previous[i][0]===address && previous[i][1])) continue
      if (/^[=+@-]/.test(address) || address.length>254 || !/^[^@\s]+@[^@\s]+$/.test(address)) continue
      sent++
      const response = UrlFetchApp.fetch(cfg.EV_URL.replace(/\/$/,'')+'/api/external/v1/verify',{
        method:'post', contentType:'application/json', headers:{'X-API-Key':cfg.EV_KEY},
        payload:JSON.stringify({email:address}), followRedirects:false, muteHttpExceptions:true
      })
      const code = response.getResponseCode()
      if (code!==200) throw new Error('Verification paused at row '+(i+2)+' (HTTP '+code+').')
      const data = JSON.parse(response.getContentText()).data
      if (sheet.getRange(i+2,col).getDisplayValue().trim()!==address) continue
      sheet.getRange(i+2,start,1,labels.length).setValues([[
        address,data.result,data.score==null?'':data.score,data.reason_code||'',
        (data.assessment||{}).action||'',data.verified_at||''
      ]])
    }
    SpreadsheetApp.flush()
  } finally {
    lock.releaseLock()
  }
}
