import { UploadCloud, FileSpreadsheet, X, Upload, Loader2 } from 'lucide-react'
import Button from '@/components/ui/Button'

export default function UploadZone({dragActive,onDragEnter,onDragLeave,onDragOver,onDrop,fileInputRef,onFileSelect,
  selectedFile,preview,split,onSplit,inspect,onRemoveFile,onUpload,uploadPending,maxFileSizeMB,forceFresh,onForceFreshChange}){
  return <div className="card !p-4">
    <input type="file" ref={fileInputRef} className="hidden" onChange={onFileSelect} accept=".csv,.xlsx,.xls" disabled={uploadPending}/>
    {!selectedFile ? <div onDragEnter={onDragEnter} onDragLeave={onDragLeave} onDragOver={onDragOver} onDrop={onDrop}
      className={'border-2 border-dashed rounded-xl p-5 flex flex-wrap items-center gap-4 '+(dragActive?'border-[var(--primary)] bg-violet-500/10':'bg-[var(--background)]')}>
      <span className="p-3 rounded-xl text-[var(--primary)] bg-violet-500/10"><UploadCloud size={26}/></span>
      <div className="flex-1 min-w-40">
        <h2 className="font-semibold">Drop a CSV or Excel file here</h2>
        <p className="text-sm text-[var(--foreground-muted)] mt-1">Include an <strong>email</strong> column. CSV, XLSX or XLS up to {maxFileSizeMB} MB.</p>
      </div>
      <Button onClick={()=>fileInputRef.current?.click()}>Choose file</Button>
    </div> : <div className="space-y-4">
      <div className="flex items-center gap-3">
        <FileSpreadsheet size={24} className="text-[var(--primary)] shrink-0"/>
        <div className="min-w-0 flex-1">
          <p className="font-semibold break-all">{selectedFile.name}</p>
          <p className="text-sm text-[var(--foreground-muted)]">{Math.ceil(selectedFile.size/1024).toLocaleString()} KB</p>
        </div>
        <button type="button" aria-label="Remove file" className="p-2" disabled={uploadPending || preview?.loading} onClick={onRemoveFile}><X size={18}/></button>
      </div>
      <div role="status" className="bg-[var(--background)] p-3 rounded-lg text-sm">
        {!preview || preview.loading?'Reading file...':preview.problem?<span className="text-error">{preview.problem}</span>:
          preview.supported?<div className="flex flex-wrap gap-4">
            <strong>{(split?preview.expandedUnique:preview.unique).toLocaleString()} unique entries</strong>
            <span>{(split?preview.expandedDuplicates:preview.duplicates).toLocaleString()} duplicates</span><span>{preview.skipped.toLocaleString()} skipped</span>
            <span>Column &middot; {preview.emailColumn}</span>
          </div>:'Address and duplicate counts will appear after upload.'}
      </div>
      {!!preview?.typos?.length && !preview.loading && <details open className="rounded-xl border border-amber-500/50 bg-amber-500/5 p-3 text-sm">
        <summary className="font-semibold cursor-pointer">Possible domain typos · {preview.typos.reduce((n,t)=>n+t.count,0).toLocaleString()} unique entries</summary>
        <p className="my-2">Confirm these domains in the source file. Suggestions are never applied automatically.</p>
        <ul className="max-h-40 overflow-y-auto space-y-1">
          {preview.typos.map(t=><li key={t.source} className="flex flex-wrap justify-between gap-2">
            <span>{t.source} → <strong>{t.target}</strong>?</span>
            <span>{t.count} {t.count===1?'address':'addresses'}</span>
          </li>)}
        </ul>
      </details>}
      {preview && !preview.loading && !preview.problem && (!preview.supported || preview.multiple>0 || preview.inspected) &&
        <div className="rounded-lg border p-3 text-sm space-y-2">
          {preview.multiple>0 && <p>{preview.multiple} rows contain multiple @ signs. Unsplit lists may be marked invalid.</p>}
          {!preview.inspected ? <button type="button" disabled={uploadPending} className="underline font-medium" onClick={inspect}>Send file for split preview only</button> : <>
            <p>{preview.splittable} rows can be split. {preview.multiple-preview.splittable} need manual review.</p>
            {!!preview.review.length && <p>Check rows {preview.review.join(', ')}.</p>}
            {preview.splittable>0 && <>
              <p>{preview.examples.map(x=>'Row '+x.row+' gives '+x.addresses+' addresses').join(' / ')}</p>
              <label className="flex gap-2 items-start"><input type="checkbox" checked={split} disabled={uploadPending} onChange={e=>onSplit(e.target.checked)}/>
                Split complete lists before verification. The stored CSV and export will repeat the other columns for each address. Your local file stays unchanged.</label>
            </>}
          </>}
        </div>}
      <div className="flex flex-wrap items-center justify-between gap-4">
        <label className="flex items-start gap-2 cursor-pointer text-sm">
          <input type="checkbox" className="mt-1 accent-[var(--primary)]" checked={forceFresh} disabled={uploadPending} onChange={e=>onForceFreshChange(e.target.checked)}/>
          <span>Run fresh checks<span className="block text-xs text-[var(--foreground-muted)]">Skip saved DNS and mailbox results. This may take longer.</span></span>
        </label>
        <Button disabled={!preview || preview.loading || !!preview.problem || uploadPending} onClick={onUpload}>
          {uploadPending?<Loader2 size={16} className="animate-spin"/>:<Upload size={16}/>}{uploadPending?'Uploading...':'Start verification'}
        </Button>
      </div>
    </div>}
  </div>
}
