import { useRef, useState } from 'react';
import type { Contact, MapperAPI, MirrorStatus, Profile } from '../types';
import Icon from './Icon';
import MirrorVideo from './MirrorVideo';
import MirrorAudioToggle from './MirrorAudioToggle';
import { activeMirrorSource, mirrorSourceName } from '../mirror-source';

export const inputLabels: Record<string, string> = { left_stick: '左摇杆', right_stick: '右摇杆', rs: 'RS', a: 'A', b: 'B', x: 'X', y: 'Y', lb: 'LB', rb: 'RB', lt: 'LT', rt: 'RT' };
export function mappingKeys(profile: Profile) {
  const buttons = Object.keys(profile.buttons);
  const preferred = ['a', 'b', 'x', 'y', 'lb', 'rb', 'lt', 'rt', 'rs'];
  return ['left_stick', ...(profile.right_stick ? ['right_stick'] : []), ...preferred.filter(key => key in profile.buttons), ...buttons.filter(key => !preferred.includes(key))];
}
export function contactPoint(contact: Contact, orientation: Profile['orientation']) {
  const u = contact.x / 65535, v = contact.y / 65535;
  return orientation === 'landscape-left' ? [v, 1 - u] : orientation === 'landscape-right' ? [1 - v, u] : [u, v];
}
interface Props {
  profile: Profile; selected: string; onSelect: (id: string) => void;
  onPoint: (id: string, point: [number, number]) => void; active: Contact[]; running: boolean;
  showMarkers: boolean; onToggleMarkers: () => void; onConnect: () => void;
  api: MapperAPI; mirrorStatus: MirrorStatus; floatWindowOpen: boolean;
}
export default function MappingCanvas({ profile, selected, onSelect, onPoint, active, running, showMarkers, onToggleMarkers, onConnect, api, mirrorStatus, floatWindowOpen }: Props) {
  const [floatWindowError, setFloatWindowError] = useState('');
  const [liveSize, setLiveSize] = useState<[number, number]>([0, 0]);
  const [liveFresh, setLiveFresh] = useState(false);
  const drag = useRef<{ key: string; pointer: number; startX: number; startY: number; offsetX: number; offsetY: number; moved: boolean } | null>(null);
  const surface = useRef<HTMLDivElement>(null);
  const section = useRef<HTMLElement>(null);
  function begin(event: React.PointerEvent, key: string) {
    event.preventDefault(); event.stopPropagation(); onSelect(key);
    if (running || !frameLive || liveOrientationMismatch) return;
    const logical = key === 'left_stick' ? profile.left_stick.center : key === 'right_stick' ? profile.right_stick?.center : profile.buttons[key];
    const box = surface.current!.getBoundingClientRect();
    const offsetX = logical ? event.clientX - (box.left + logical[0] * box.width) : 0;
    const offsetY = logical ? event.clientY - (box.top + logical[1] * box.height) : 0;
    drag.current = { key, pointer: event.pointerId, startX: event.clientX, startY: event.clientY, offsetX, offsetY, moved: false };
    surface.current!.setPointerCapture(event.pointerId);
  }
  function toggleFloatWindow() {
    if (!api.openFloatWindow) {
      setFloatWindowError('当前桌面端尚未提供悬浮投屏窗口。');
      return;
    }
    setFloatWindowError('');
    const showError = (reason: unknown) => setFloatWindowError(reason instanceof Error ? reason.message : String(reason));
    try {
      void Promise.resolve(api.openFloatWindow()).catch(showError);
    } catch (reason) {
      showError(reason);
    }
  }
  const frameLive = mirrorStatus.phase === 'streaming' && liveFresh && liveSize[0] > 0 && liveSize[1] > 0;
  const displaySize: [number, number] = liveSize[0] > 0 ? liveSize : mirrorStatus.width > 0 && mirrorStatus.height > 0 ? [mirrorStatus.width, mirrorStatus.height] : profile.orientation === 'portrait' ? [1488, 2266] : [2266, 1488];
  const imageRatio = displaySize[0] / displaySize[1];
  const liveOrientationMismatch = frameLive && ((profile.orientation === 'portrait') !== (liveSize[1] > liveSize[0]));
  const liveSourceName = mirrorSourceName(activeMirrorSource(mirrorStatus));
  const keys = mappingKeys(profile);
  const emptyTitle = mirrorStatus.phase === 'starting' ? '正在连接 iPad' : mirrorStatus.phase === 'error' ? '投屏连接失败' : mirrorStatus.phase === 'streaming' && mirrorStatus.frameAgeMs !== null && mirrorStatus.frameAgeMs > 1500 ? '实时画面已中断' : mirrorStatus.running ? '等待实时画面' : '尚未连接实时画面';
  const emptyHint = mirrorStatus.phase === 'error' ? mirrorStatus.error || mirrorStatus.message : mirrorStatus.phase === 'starting' ? '投屏服务正在启动，收到画面后会自动显示。' : mirrorStatus.running ? liveSourceName === 'AirPlay' ? '在 iPad 控制中心打开“屏幕镜像”，选择 Controller Mapping。' : '请保持 iPad 解锁并信任此电脑，收到画面后会自动显示。' : '连接 iPad 并开启 USB 或 AirPlay 投屏，画面会自动显示在这里。';
  return <section ref={section} className="canvas-section" aria-label="可视化键位校准">
    <div className="canvas-toolbar"><div className="canvas-toolgroup"><span className="canvas-live-status"><i className={`status-dot ${frameLive ? 'on' : ''}`} />实时画面</span><button className={`text-tool marker-toggle ${showMarkers ? 'enabled' : ''}`} disabled={!frameLive} aria-pressed={showMarkers} onClick={onToggleMarkers}><Icon name="crosshair" size={15} />键位标记</button></div><div className="canvas-toolgroup"><button type="button" className={`text-tool float-launch ${floatWindowOpen ? 'enabled' : ''}`} aria-pressed={floatWindowOpen} aria-label={floatWindowOpen ? '关闭悬浮投屏窗口' : '打开悬浮投屏窗口'} title={floatWindowOpen ? '关闭悬浮投屏窗口' : '打开悬浮投屏窗口'} onClick={toggleFloatWindow}><Icon name="pip" size={15} />悬浮小窗</button>{mirrorStatus.running && activeMirrorSource(mirrorStatus) === 'airplay' && mirrorStatus.audioSupported !== false && <MirrorAudioToggle api={api} status={mirrorStatus} deviceId={mirrorStatus.selectedDeviceId} source="airplay" compact />}<button className="icon-button" aria-label="画面全屏" title="画面全屏" onClick={() => { if (document.fullscreenElement) void document.exitFullscreen(); else void section.current?.requestFullscreen(); }}><Icon name="maximize" size={16} /></button></div></div>
    {floatWindowError && <div className="orientation-warning" role="alert"><Icon name="help" size={14} />{floatWindowError}</div>}
    <div className="canvas-wrap">
      <div className="mapping-surface" ref={surface} style={{ aspectRatio: imageRatio, '--image-ratio': imageRatio } as React.CSSProperties}
        onPointerMove={event => { const current = drag.current; if (!current || current.pointer !== event.pointerId) return; if (!current.moved) { if (Math.hypot(event.clientX - current.startX, event.clientY - current.startY) < 2) return; current.moved = true; } if (!running && frameLive && !liveOrientationMismatch) { const rect = surface.current!.getBoundingClientRect(); onPoint(current.key, [Math.max(0, Math.min(1, (event.clientX - current.offsetX - rect.left) / rect.width)), Math.max(0, Math.min(1, (event.clientY - current.offsetY - rect.top) / rect.height))]); } }}
        onPointerUp={event => { if (drag.current && event.pointerId === drag.current.pointer) { drag.current = null; if (surface.current?.hasPointerCapture(event.pointerId)) surface.current.releasePointerCapture(event.pointerId); } }}
        onPointerCancel={() => { drag.current = null; }}>
        <MirrorVideo api={api} status={mirrorStatus} deviceId={mirrorStatus.selectedDeviceId} frozen={false} onFrameSize={setLiveSize} onLiveFresh={setLiveFresh} className="mapping-live-video" unavailableContent={<div className="canvas-empty" role="status"><span className="canvas-empty-icon"><Icon name="ipad" size={30} /></span><strong>{emptyTitle}</strong><span>{emptyHint}</span><button className="button primary" onClick={onConnect}><Icon name="link" size={15} />连接 iPad</button></div>} />
        {frameLive && showMarkers && keys.map(key => {
          const stick = key === 'left_stick' ? profile.left_stick : key === 'right_stick' ? profile.right_stick : null;
          const position = stick ? stick.center : profile.buttons[key];
          if (!position) return null;
          const chosen = selected === key;
          return <button key={key} aria-label={`定位${inputLabels[key] ?? key}`} title={key === 'rs' ? 'RS · 右摇杆按下 / 辅助防守' : undefined} className={`map-marker ${stick ? 'stick-marker' : 'button-marker'} ${key === 'rs' && profile.right_stick && Math.abs(position[0]-profile.right_stick.center[0]) < 1e-6 && Math.abs(position[1]-profile.right_stick.center[1]) < 1e-6 ? 'marker-overlap' : ''} ${chosen ? 'chosen' : ''} marker-${key}`} style={{ left: `${position[0] * 100}%`, top: `${position[1] * 100}%`, ...(stick ? { width: `${stick.radius[0] * 200}%`, height: `${stick.radius[1] * 200}%` } : {}) }} onPointerDown={event => begin(event, key)} onClick={() => onSelect(key)}>
            {stick ? <><span className="marker-cross" /><span className="stick-ring-center" /><span className="stick-marker-label">{key === 'left_stick' ? 'L' : 'R'}</span>{chosen && <span className="selected-corner" />}</> : <span>{inputLabels[key] ?? key.toUpperCase()}</span>}
          </button>;
        })}
        {frameLive && active.map(contact => { const [x, y] = contactPoint(contact, profile.orientation); return <span key={contact.identity} className="live-contact" style={{ left: `${x * 100}%`, top: `${y * 100}%` }}>{contact.identity + 1}</span>; })}
      </div>{liveOrientationMismatch && <div className="orientation-warning" role="alert"><Icon name="help" size={14} />实时画面为{liveSize[1] > liveSize[0] ? '竖屏' : '横屏'}，配置为{profile.orientation === 'portrait' ? '竖屏' : '横屏'}；请调整画面方向后开始映射。</div>}<div className="canvas-caption"><span><Icon name={frameLive ? 'pointer' : 'radio'} size={13} />{!frameLive ? '等待实时画面连接' : running ? '映射运行中 · 坐标编辑已锁定' : `${liveSourceName} 实时画面 · 可拖动校准标记`}</span><span>{frameLive ? `${displaySize[0]} × ${displaySize[1]} · 实时画面` : '连接后自动显示'}<i />{profile.orientation === 'portrait' ? '竖屏' : '横屏'}<i />适应画布</span></div>
    </div>
  </section>;
}
