const {test} = require('node:test')
const assert = require('node:assert/strict')
const fs = require('node:fs')
const vm = require('node:vm')

test('Sheets sync keeps original cells and skips rows already verified',()=>{
  const rows=[['Email','Company'],['alex@example.org','Acme']]
  const sheet={
    getLastRow:()=>rows.length, getLastColumn:()=>rows[0].length, getMaxColumns:()=>26,
    getRange(r,c,n=1,w=1){
      return {
        getDisplayValue:()=>rows[r-1][c-1],
        getDisplayValues:()=>rows.slice(r-1,r-1+n).map(row=>row.slice(c-1,c-1+w)),
        setValues:values=>values.forEach((line,i)=>line.forEach((value,j)=>{rows[r-1+i][c-1+j]=value})),
      }
    },
  }
  let checks=0
  const context={
    LockService:{getScriptLock:()=>({tryLock:()=>true,releaseLock(){}})},
    PropertiesService:{getScriptProperties:()=>({getProperties:()=>({
      EV_URL:'https://verifier.example.org',EV_KEY:'test',SHEET_ID:'id',TAB_NAME:'Contacts'
    })})},
    SpreadsheetApp:{openById:()=>({getSheetByName:()=>sheet}),flush(){}},
    UrlFetchApp:{fetch(url,options){
      checks++
      assert.equal(url,'https://verifier.example.org/api/external/v1/verify')
      assert.equal(options.followRedirects,false)
      return {getResponseCode:()=>200,getContentText:()=>JSON.stringify({data:{
        result:'unsafe',score:0,reason_code:'DOMAIN_NOT_FOUND',assessment:{action:'hold'}
      }})}
    }},
  }
  vm.runInNewContext(fs.readFileSync('public/sheets.gs','utf8'),context)
  context.syncVerification()
  context.syncVerification()
  assert.equal(checks,1)
  assert.deepEqual(rows[1],['alex@example.org','Acme','alex@example.org','unsafe',0,'DOMAIN_NOT_FOUND','hold',''])
  rows[1][0]='new@example.org'
  context.syncVerification()
  assert.equal(checks,2)
  assert.equal(rows[1][2],'new@example.org')
})
