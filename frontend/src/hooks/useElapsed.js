import {useEffect, useState} from 'react'
import {useIsTabVisible} from './useIsTabVisible'

// Derive elapsed time from the response timestamp, including time spent hidden.
export function useElapsed(updatedAt, ticking) {
  const visible = useIsTabVisible()
  const [now, setNow] = useState(Date.now)
  useEffect(()=>{
    if (!visible || !ticking) return
    setNow(Date.now())
    const timer = setInterval(()=>setNow(Date.now()), 1000)
    return ()=>clearInterval(timer)
  }, [visible, ticking, updatedAt])
  return updatedAt && ticking ? Math.max(0, Math.floor((now-updatedAt)/1000)) : 0
}
