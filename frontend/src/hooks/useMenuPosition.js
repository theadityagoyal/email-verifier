import { useEffect } from 'react'
import { useEscapeToClose } from './useEscapeToClose'

export function useMenuPosition(open, setOpen, reposition) {
  useEscapeToClose(open, () => setOpen(false))
  useEffect(() => {
    if (!open) return
    window.addEventListener('scroll', reposition, true)
    window.addEventListener('resize', reposition)
    return () => {
      window.removeEventListener('scroll', reposition, true)
      window.removeEventListener('resize', reposition)
    }
  }, [open, reposition])
}
