import { useCallback, useEffect, useId, useLayoutEffect, useRef, useState, type KeyboardEvent } from 'react';
import { createPortal } from 'react-dom';
import Icon from './Icon';
import './Select.css';

export interface SelectOption {
  value: string;
  label: string;
  description?: string;
  disabled?: boolean;
}

interface Props {
  label: string;
  value: string;
  onChange: (value: string) => void;
  options: SelectOption[];
  disabled?: boolean;
  placeholder?: string;
  className?: string;
}

/** A select-only combobox. The top-layer popover escapes scrolling panels and fullscreen containers. */
export default function Select({ label, value, onChange, options, disabled = false, placeholder = '请选择', className = '' }: Props) {
  const id = useId();
  const listId = `${id}-options`;
  const trigger = useRef<HTMLButtonElement>(null);
  const panel = useRef<HTMLDivElement>(null);
  const search = useRef({ text: '', at: 0 });
  const [open, setOpen] = useState(false);
  const [active, setActive] = useState(-1);
  const selected = options.findIndex(option => option.value === value);
  const selectedOption = options[selected];
  const enabled = options.flatMap((option, index) => option.disabled ? [] : [index]);
  const unavailable = disabled || enabled.length === 0;
  const expanded = open && !unavailable;
  const close = useCallback((restoreFocus = false) => {
    setOpen(false);
    search.current = { text: '', at: 0 };
    if (restoreFocus) trigger.current?.focus({ preventScroll: true });
  }, []);

  function show(index = selected >= 0 && !options[selected].disabled ? selected : enabled[0]) {
    if (unavailable) return;
    search.current = { text: '', at: 0 };
    setActive(index ?? -1);
    setOpen(true);
  }

  function choose(index: number) {
    const option = options[index];
    if (unavailable || !option || option.disabled) return;
    close(true);
    if (option.value !== value) onChange(option.value);
  }

  useEffect(() => {
    if (unavailable) close();
    else if (expanded && (!options[active] || options[active].disabled)) {
      setActive(selected >= 0 && !options[selected].disabled ? selected : enabled[0]);
    }
  }, [active, close, enabled, expanded, options, selected, unavailable]);

  useLayoutEffect(() => {
    if (!expanded) return;
    const popup = panel.current;
    const control = trigger.current;
    if (!popup || !control) return;
    const place = () => {
      const bounds = control.getBoundingClientRect();
      const viewport = window.visualViewport;
      const viewWidth = viewport?.width ?? window.innerWidth;
      const viewHeight = viewport?.height ?? window.innerHeight;
      const originX = viewport?.offsetLeft ?? 0;
      const originY = viewport?.offsetTop ?? 0;
      const margin = 12, gap = 6;
      if (bounds.bottom < originY || bounds.top > originY + viewHeight) { close(); return; }
      const width = Math.min(Math.max(bounds.width, 260), Math.max(0, viewWidth - margin * 2));
      popup.style.width = `${width}px`;
      const below = Math.max(0, originY + viewHeight - margin - bounds.bottom - gap);
      const above = Math.max(0, bounds.top - originY - margin - gap);
      const desired = Math.min(popup.scrollHeight + 2, 360);
      const bottom = below >= desired || below >= above;
      popup.style.maxHeight = `${Math.min(360, bottom ? below : above)}px`;
      const height = popup.getBoundingClientRect().height;
      popup.style.left = `${Math.round(Math.max(originX + margin, Math.min(bounds.left, originX + viewWidth - margin - width)))}px`;
      popup.style.top = `${Math.round(bottom ? bounds.bottom + gap : Math.max(originY + margin, bounds.top - gap - height))}px`;
      popup.dataset.placement = bottom ? 'bottom' : 'top';
      popup.style.visibility = 'visible';
    };
    popup.showPopover();
    place();
    const dismiss = (event: PointerEvent | FocusEvent) => {
      const target = event.target as Node;
      if (!control.contains(target) && !popup.contains(target)) close();
    };
    const reposition = (event: Event) => { if (!popup.contains(event.target as Node)) place(); };
    const blur = () => close();
    const observer = new ResizeObserver(place);
    observer.observe(control);
    observer.observe(popup);
    document.addEventListener('pointerdown', dismiss, true);
    document.addEventListener('focusin', dismiss);
    document.addEventListener('scroll', reposition, true);
    window.addEventListener('resize', place);
    window.addEventListener('blur', blur);
    window.visualViewport?.addEventListener('resize', place);
    window.visualViewport?.addEventListener('scroll', place);
    return () => {
      observer.disconnect();
      document.removeEventListener('pointerdown', dismiss, true);
      document.removeEventListener('focusin', dismiss);
      document.removeEventListener('scroll', reposition, true);
      window.removeEventListener('resize', place);
      window.removeEventListener('blur', blur);
      window.visualViewport?.removeEventListener('resize', place);
      window.visualViewport?.removeEventListener('scroll', place);
      if (popup.isConnected && popup.matches(':popover-open')) popup.hidePopover();
    };
  }, [close, expanded]);

  useLayoutEffect(() => {
    if (!expanded || active < 0 || !panel.current) return;
    const popup = panel.current;
    const option = popup.querySelector<HTMLElement>(`[data-option-index="${active}"]`);
    if (!option) return;
    const top = option.offsetTop, bottom = top + option.offsetHeight;
    if (top < popup.scrollTop + 6) popup.scrollTop = Math.max(0, top - 6);
    else if (bottom > popup.scrollTop + popup.clientHeight - 6) popup.scrollTop = bottom - popup.clientHeight + 6;
  }, [active, expanded]);

  function handleKey(event: KeyboardEvent<HTMLButtonElement>) {
    if (unavailable || event.nativeEvent.isComposing) return;
    const { key } = event;
    if (key === 'Tab') { close(); return; }
    if (key === 'Escape' && expanded) { event.preventDefault(); event.stopPropagation(); close(true); return; }
    if (event.ctrlKey || event.metaKey || event.altKey && key !== 'ArrowDown' && key !== 'ArrowUp') return;
    if (key === 'ArrowDown' || key === 'ArrowUp') {
      event.preventDefault();
      if (expanded && event.altKey && key === 'ArrowUp') { close(true); return; }
      if (!expanded) show(selected >= 0 && !options[selected].disabled ? selected : key === 'ArrowUp' ? enabled.at(-1) : enabled[0]);
      else {
        const index = enabled.indexOf(active);
        setActive(enabled[Math.max(0, Math.min(enabled.length - 1, index + (key === 'ArrowDown' ? 1 : -1)))]);
      }
    } else if (key === 'Home' || key === 'End') {
      event.preventDefault();
      const index = key === 'Home' ? enabled[0] : enabled.at(-1)!;
      if (expanded) setActive(index); else show(index);
    } else if (key === 'Enter' || key === ' ') {
      event.preventDefault();
      if (expanded) choose(active); else show();
    } else if (key.length === 1) {
      const now = performance.now();
      const previous = now - search.current.at < 700 ? search.current.text : '';
      const text = `${previous}${key}`.normalize('NFKC').toLocaleLowerCase();
      search.current = { text, at: now };
      const query = Array.from(text).every(character => character === text[0]) ? text[0] : text;
      const start = expanded ? active : selected;
      const order = [...enabled.filter(index => index > start), ...enabled.filter(index => index <= start)];
      const match = order.find(index => options[index].label.normalize('NFKC').toLocaleLowerCase().startsWith(query));
      if (match !== undefined) {
        event.preventDefault();
        if (expanded) setActive(match);
        else { setActive(match); setOpen(true); }
      }
    }
  }

  return <span className={`app-select ${className}`}>
    <button ref={trigger} type="button" className={`select-trigger ${expanded ? 'is-open' : ''} ${selectedOption ? '' : 'is-placeholder'}`}
      role="combobox" aria-label={label} aria-haspopup="listbox" aria-expanded={expanded} aria-controls={expanded ? listId : undefined}
      aria-activedescendant={expanded && active >= 0 ? `${id}-option-${active}` : undefined} disabled={unavailable}
      title={[selectedOption?.label || placeholder, selectedOption?.description].filter(Boolean).join(' · ')}
      onClick={() => expanded ? close() : show()} onKeyDown={handleKey}>
      <span className="select-value">{selectedOption?.label || placeholder}</span><Icon name="chevron" size={15} />
    </button>
    {expanded && createPortal(<div ref={panel} id={listId} role="listbox" aria-label={`${label}选项`} className="select-popup" popover="manual">
      {options.map((option, index) => <div key={option.value} id={`${id}-option-${index}`} role="option" aria-selected={option.value === value}
        aria-disabled={option.disabled || undefined} className={`select-option ${index === active ? 'is-active' : ''}`} data-option-index={index}
        onPointerEnter={event => { if (event.pointerType !== 'touch' && !option.disabled) setActive(index); }}
        onPointerDown={event => event.preventDefault()} onClick={() => choose(index)}>
        <span className="select-option-copy"><span className="select-option-label">{option.label}</span>{option.description && <span className="select-option-description">{option.description}</span>}</span>
        <span className="select-option-check">{option.value === value && <Icon name="check" size={16} />}</span>
      </div>)}
    </div>, document.body)}
  </span>;
}
