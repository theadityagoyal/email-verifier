import { useState, useEffect, useRef, useCallback } from 'react';
import { createPortal } from 'react-dom';
import { Download, ChevronDown, Layers, ShieldCheck, ShieldAlert, ShieldX } from 'lucide-react';
import Button from '@/components/ui/Button';
import { downloadJobResults } from '@/services/api';
import toast from 'react-hot-toast'

const FILTER_OPTIONS = [
  { key: 'latest', label: 'Latest results CSV', icon: Download, iconColor: 'text-[var(--primary)]' },
  { key: 'all', label: 'Original results CSV', icon: Layers, iconColor: 'text-[var(--foreground-muted)]' },
  { key: 'safe', label: 'Still safe · unblocked', icon: ShieldCheck, iconColor: 'text-success' },
  { key: 'risky', label: 'Original risky only', icon: ShieldAlert, iconColor: 'text-warning' },
  { key: 'unknown', label: 'Original unknown only', icon: ShieldAlert, iconColor: 'text-slate-500' },
  { key: 'unsafe', label: 'Original unsafe only', icon: ShieldX, iconColor: 'text-error' },
];

const MENU_WIDTH = 224;

/**
 * Dropdown for downloading a completed bulk job's results, filtered by
 * bucket (all/safe/risky/unsafe).
 *
 * FIX: previously rendered as a plain `position: absolute` child of
 * JobCard, whose outer wrapper has `overflow-hidden` (for the card's
 * rounded corners) — the dropdown's lower portion was getting silently
 * clipped by the card's own boundary. Now rendered via a React portal
 * straight into document.body with `position: fixed` coordinates computed
 * from the trigger button's real screen position, so it always paints on
 * top of everything regardless of any ancestor's overflow/clipping.
 */
export default function JobDownloadMenu({ jobId, fileName, onMissing, block = false }) {
  const [open, setOpen] = useState(false);
  const [coords, setCoords] = useState({ top: 0, left: 0 });
  const triggerRef = useRef(null);
  const [busy,setBusy] = useState(false)
  async function download(key){
    if(busy) return
    setOpen(false)
    setBusy(true)
    try {
      const result=await downloadJobResults(jobId,key,fileName)
      if(result.missing) {
        onMissing(result)
        toast('Original sheet missing. Download includes saved results only.')
      }
    } catch (err) {
      if(err.status===410) onMissing({available:0})
      else toast.error('Could not download results. Please retry.')
    } finally { setBusy(false) }
  }

  const updatePosition = useCallback(() => {
    if (!triggerRef.current) return;
    const rect = triggerRef.current.getBoundingClientRect();
    const left = block
      ? rect.left
      : Math.max(8, rect.right - MENU_WIDTH); // right-align to trigger, never off-screen left
    setCoords({
      top: rect.bottom + 260 > window.innerHeight ? Math.max(8, rect.top - 260) : rect.bottom + 5,
      left: Math.max(8,Math.min(left,window.innerWidth-MENU_WIDTH-8)),
    });
  }, [block]);

  const toggleOpen = () => {
    if (!open) updatePosition();
    setOpen((v) => !v);
  };

  useEffect(() => {
    if (!open) return;
    const handleKey = (e) => {
      if (e.key === 'Escape') setOpen(false);
    };
    const handleReposition = () => updatePosition();
    window.addEventListener('keydown', handleKey);
    window.addEventListener('scroll', handleReposition, true);
    window.addEventListener('resize', handleReposition);
    return () => {
      window.removeEventListener('keydown', handleKey);
      window.removeEventListener('scroll', handleReposition, true);
      window.removeEventListener('resize', handleReposition);
    };
  }, [open, updatePosition]);

  return (
    <div onClick={(e) => e.stopPropagation()}>
      {block ? (
        <button
          ref={triggerRef}
          type="button"
          disabled={busy} onClick={toggleOpen}
          className="inline-flex items-center gap-2 px-4 py-2 bg-[color:color-mix(in_srgb,var(--primary)_10%,transparent)] text-[var(--primary)] rounded-lg hover:bg-[color:color-mix(in_srgb,var(--primary)_20%,transparent)] transition-colors text-sm font-medium"
          aria-haspopup="true"
          aria-expanded={open}
        >
          <Download className="h-4 w-4" />
          Download Results
          <ChevronDown className={`h-3.5 w-3.5 transition-transform duration-200 ${open ? 'rotate-180' : ''}`} />
        </button>
      ) : (
        <div ref={triggerRef} className="inline-block">
          <Button
            variant="outline"
            size="sm"
            disabled={busy} onClick={toggleOpen}
            aria-haspopup="true"
            aria-expanded={open}
          >
            <Download className="h-3.5 w-3.5" />
            {busy?'Saving...':'Download'}
            <ChevronDown className={`h-3 w-3 transition-transform duration-200 ${open ? 'rotate-180' : ''}`} />
          </Button>
        </div>
      )}

      {open &&
        createPortal(
          <>
            <div className="fixed inset-0 z-[100]" onClick={() => setOpen(false)} />
            <div
              onClick={(e) => e.stopPropagation()}
              className="fixed z-[101] rounded-xl border border-[var(--border)] bg-[var(--card)] shadow-xl py-1.5 overflow-y-auto max-h-[85vh]"
              style={{ top: coords.top, left: coords.left, width: MENU_WIDTH }}
            >
              {FILTER_OPTIONS.map(({ key, label, icon: Icon, iconColor }) => (
                <button type="button"
                  key={key}
                  onClick={() => download(key)}
                  className="w-full flex items-center gap-2 px-3.5 py-2 text-sm text-[var(--foreground-secondary)] hover:bg-[var(--card-hover)] transition-colors"
                >
                  <Icon className={`h-3.5 w-3.5 ${iconColor}`} />
                  {label}
                </button>
              ))}
            </div>
          </>,
          document.body
        )}
    </div>
  );
}
