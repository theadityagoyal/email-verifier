import { domainSuggestion } from './domainSuggestion.js'

// Compare Unicode domains and their ASCII aliases without changing the uploaded file.
function addressKey(value){
  const at=value.indexOf('@')
  if(at<1 || at!==value.lastIndexOf('@') || value.length>254) return value
  const domain=value.slice(at+1)
  if(!/[^\x00-\x7f]/.test(domain) || /[^\x00-\x7f]/.test(value.slice(0,at)) ||
      !/^[\p{L}\p{M}\p{N}.-]+$/u.test(domain)) return value
  try {
    return value.slice(0,at+1)+new URL('https://'+domain).hostname
  } catch {
    return value
  }
}

/** Preview small UTF-8 CSVs locally. Leave unusual formats and large files to the server. */
export async function previewUploadFile(file){
  if(!/\.csv$/i.test(file.name) || file.size>2*1024*1024) return {supported:false}
  const text=await file.text()
  if(text.includes('\uFFFD')) return {supported:false}
  const lines=text.replace(/^\uFEFF/,'').split(/\r\n?|\n/).filter(line=>line.trim())
  if(!lines.length) return {supported:true,problem:'This file is empty.'}
  function cells(line){
    const values=[]
    let value='',quoted=false
    for(let i=0;i<line.length;i++){
      const ch=line[i]
      if(ch==='"'){
        if(quoted && line[i+1]==='"'){value+='"';i++}
        else quoted=!quoted
      } else if(ch===',' && !quoted){values.push(value.trim());value=''}
      else value+=ch
    }
    if(quoted) return null
    return [...values,value.trim()]
  }
  const header=cells(lines[0])
  if(!header) return {supported:false}
  let col=-1
  const labels=header.map(value=>value.replace(/[_-]+/g,' '))
  const metadata=/\b(status|score|verified|verification|validity|validation|opt out|bounce|sent|opened)\b/i
  for(const pattern of [/^email$/i,/^e mail$/i,/\be ?mail\b/i,/\bmail\b/i]){
    col=labels.findIndex(v=>!v.includes('@') && !metadata.test(v) && pattern.test(v))
    if(col>=0) break
  }
  if(col<0 && header.some(v=>/^[^@\s]+@[^@\s]+$/.test(v))) return {supported:true,problem:'Add an email header above the first address so it is not skipped.'}
  if(col<0){
    // Match the server's non-empty sample for sheets labelled "Contact", etc.
    const samples=labels.map(label=>metadata.test(label)?0:10)
    for(let i=1;i<lines.length && col<0;i++){
      const row=cells(lines[i])
      if(!row || row.length>header.length) return {supported:false}
      col=row.findIndex((cell,j)=>{
        if(!cell || !samples[j]) return false
        samples[j]--
        return cell.includes('@')
      })
    }
    if(col<0 || header[col].includes('@')) return {supported:false}
  }
  const seen=new Set()
  const typos = new Map()
  let duplicates=0, skipped=0, multiple=0
  for(let i=1;i<lines.length;i++){
    const row=cells(lines[i])
    if(!row) return {supported:false}
    if(row.length>header.length) return {supported:true,problem:'Row '+(i+1)+' has extra columns. Quote cells containing commas.'}
    const value=addressKey((row[col] || '').toLowerCase())
    if(value.indexOf('@')!==value.lastIndexOf('@')) multiple++
    if(!value.includes('@')) skipped++
    else if(seen.has(value)) duplicates++
    else {
      seen.add(value)
      const suggestion = domainSuggestion(value)
      if (suggestion) {
        const {source, target} = suggestion
        const count = (typos.get(source)?.count || 0) + 1
        typos.set(source, {source, target, count})
      }
    }
  }
  if(!seen.size) return {supported:true,problem:'No addresses found. Check the email column.'}
  return {supported:true,emailColumn:header[col],unique:seen.size,duplicates,skipped,...(multiple?{multiple}:{}),
    ...(typos.size ? {typos:[...typos.values()].sort((a,b)=>b.count-a.count)} : {})}
}
