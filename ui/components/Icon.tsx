import { Activity, ArrowDownToLine, ArrowUpFromLine, Camera, Check, ChevronDown, ChevronRight, CircleHelp, Crosshair, Ellipsis, FileCode2, Gamepad2, Link2, Maximize2, Minus, MonitorSmartphone, MousePointer2, Pause, PictureInPicture2, Pin, PinOff, Play, Radio, RefreshCw, RotateCcw, Save, Settings2, ShieldCheck, SlidersHorizontal, Square, Usb, Volume2, VolumeX, X } from 'lucide-react';

const icons = { activity: Activity, download: ArrowDownToLine, upload: ArrowUpFromLine, camera: Camera, check: Check, chevron: ChevronDown, right: ChevronRight, help: CircleHelp, crosshair: Crosshair, more: Ellipsis, code: FileCode2, gamepad: Gamepad2, link: Link2, maximize: Maximize2, minus: Minus, ipad: MonitorSmartphone, pointer: MousePointer2, pause: Pause, pin: Pin, pinOff: PinOff, pip: PictureInPicture2, play: Play, radio: Radio, refresh: RefreshCw, reset: RotateCcw, save: Save, settings: Settings2, shield: ShieldCheck, sliders: SlidersHorizontal, stop: Square, usb: Usb, volume: Volume2, mute: VolumeX, close: X };
export type IconName = keyof typeof icons;
export default function Icon({ name, size = 18, className = '' }: { name: IconName; size?: number; className?: string }) {
  const Component = icons[name];
  return <Component aria-hidden="true" size={size} strokeWidth={1.7} className={className} />;
}
