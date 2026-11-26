import { useEffect, useRef, useState, type ReactNode } from 'react';
import Icon from './Icon';

export default function ActionMenu({ label, children }: { label: string; children: ReactNode }) {
  const [open, setOpen] = useState(false);
  const container = useRef<HTMLDivElement>(null);
  const trigger = useRef<HTMLButtonElement>(null);
  useEffect(() => {
    if (!open) return;
    const dismiss = (event: PointerEvent) => {
      if (!container.current?.contains(event.target as Node)) setOpen(false);
    };
    const escape = (event: KeyboardEvent) => {
      if (event.key === 'Escape') { setOpen(false); trigger.current?.focus(); }
    };
    document.addEventListener('pointerdown', dismiss);
    document.addEventListener('keydown', escape);
    return () => {
      document.removeEventListener('pointerdown', dismiss);
      document.removeEventListener('keydown', escape);
    };
  }, [open]);
  return <div className="action-menu" ref={container}>
    <button ref={trigger} type="button" className="icon-button menu-trigger" aria-label={label} title={label} aria-expanded={open} onClick={() => setOpen(value => !value)}><Icon name="more" size={19} /></button>
    {open && <div className="action-menu-content" aria-label={label} onClick={event => { if ((event.target as Element).closest('button:not(:disabled)')) setOpen(false); }}>{children}</div>}
  </div>;
}
