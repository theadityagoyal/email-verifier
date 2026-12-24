import { Copy, Printer, RotateCcw } from 'lucide-react'
import toast from 'react-hot-toast'

async function copy(text){
  try {
    await navigator.clipboard.writeText(text)
    toast.success('Copied')
  } catch {
    toast.error('Clipboard unavailable. Select the text to copy it.')
  }
}

export default function QuickActions({email,result,onVerifyAnother}){
  return <div className="flex flex-wrap items-center gap-x-5 gap-y-3 text-sm font-medium text-[var(--primary)]">
    <button type="button" className="inline-flex items-center gap-2" onClick={()=>copy(email)}><Copy size={15}/>Copy email</button>
    <button type="button" className="inline-flex items-center gap-2" onClick={()=>copy(JSON.stringify(result,null,2))}><Copy size={15}/>Copy JSON</button>
    <button type="button" className="inline-flex items-center gap-2" onClick={()=>window.print()}><Printer size={15}/>Print or save PDF</button>
    <button type="button" className="inline-flex items-center gap-2 sm:ml-auto" onClick={onVerifyAnother}><RotateCcw size={15}/>Verify another</button>
  </div>
}
