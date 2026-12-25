/** Preview small UTF-8 CSVs locally. Leave unusual formats and large files to pandas. */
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
  if(header.some(v=>v.includes('@'))) return {supported:true,problem:'Add an email header above the first address so it is not skipped.'}
  let col=header.findIndex(v=>v.toLowerCase()==='email')
  if(col<0) col=header.findIndex(v=>/mail/i.test(v))
  if(col<0) return {supported:false}
  const seen=new Set()
  let duplicates=0, skipped=0, multiple=0
  for(let i=1;i<lines.length;i++){
    const row=cells(lines[i])
    if(!row || row.length>header.length) return {supported:false}
    const value=(row[col] || '').toLowerCase()
    if(value.indexOf('@')!==value.lastIndexOf('@')) multiple++
    if(!value.includes('@')) skipped++
    else if(seen.has(value)) duplicates++
    else seen.add(value)
  }
  if(!seen.size) return {supported:true,problem:'No addresses found. Check the email column.'}
  return {supported:true,emailColumn:header[col],unique:seen.size,duplicates,skipped,...(multiple?{multiple}:{})}
}
