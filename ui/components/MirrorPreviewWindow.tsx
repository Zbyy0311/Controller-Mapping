import { useEffect, useState } from 'react';
import { idleMirrorStatus, type MapperAPI, type MirrorStatus } from '../types';
import { previewAPI } from '../preview-api';
import MirrorAudioToggle from './MirrorAudioToggle';
import MirrorVideo from './MirrorVideo';
import Icon from './Icon';
import AppIcon from './AppIcon';
import { activeMirrorSource, hasFreshMirrorFrame, mirrorSourceName } from '../mirror-source';

const api: MapperAPI = window.mapper ?? previewAPI();
const mirrorParams = new URLSearchParams(location.search);
const floatWindow = mirrorParams.get('float') === '1';
const initialCornerRadius = [8, 12, 16, 20, 24].includes(Number(mirrorParams.get('radius')))
  ? Number(mirrorParams.get('radius')) : 16;
if (floatWindow) document.documentElement.classList.add('float-mirror-view');

export default function MirrorPreviewWindow() {
  const [status, setStatus] = useState<MirrorStatus>(idleMirrorStatus);
  const [frozen, setFrozen] = useState(false);
  const [size, setSize] = useState<[number, number]>([0, 0]);
  const [fullscreen, setFullscreen] = useState(false);
  const [liveFresh, setLiveFresh] = useState(false);
  const [floatRounded, setFloatRounded] = useState(mirrorParams.get('rounded') !== '0');
  const [floatCornerRadius, setFloatCornerRadius] = useState(initialCornerRadius);
  const params = mirrorParams;
  const clean = params.get('clean') === '1';
  const float = floatWindow;
  useEffect(() => {
    let alive = true, pending = false;
    const refresh = () => {
      if (!api.mirrorStatus || pending) return;
      pending = true;
      api.mirrorStatus().then(value => { if (alive) { setStatus(value); if (value.width > 0 && value.height > 0) setSize(current => current[0] === value.width && current[1] === value.height ? current : [value.width, value.height]); } }).catch(() => {}).finally(() => { pending = false; });
    };
    const off = api.onEvent(event => {
      if (event.event === 'fullscreen' && event.data && typeof event.data === 'object' && 'fullscreen' in event.data) setFullscreen(event.data.fullscreen === true);
      if (event.event === 'float-window-settings' && event.data && typeof event.data === 'object') {
        const settings = event.data as { rounded?: unknown; cornerRadius?: unknown };
        if (typeof settings.rounded === 'boolean') setFloatRounded(settings.rounded);
        if ([8, 12, 16, 20, 24].includes(Number(settings.cornerRadius))) setFloatCornerRadius(Number(settings.cornerRadius));
      }
      if (event.event === 'mirror-status' && event.data && typeof event.data === 'object') {
        const value = event.data as MirrorStatus;
        if (alive) { setStatus(value); if (value.width > 0 && value.height > 0) setSize(current => current[0] === value.width && current[1] === value.height ? current : [value.width, value.height]); }
      }
    });
    refresh();
    api.getFullscreen?.().then(setFullscreen).catch(() => {});
    const timer = window.setInterval(refresh, 600);
    return () => { alive = false; off(); window.clearInterval(timer); };
  }, []);

  const width = size[0] || status.width || 16, height = size[1] || status.height || 9;
  const source = activeMirrorSource(status);
  const sourceName = mirrorSourceName(source);
  const fresh = liveFresh && hasFreshMirrorFrame(status);
  const statusText = fresh ? `${sourceName} 画面正在接收` : status.phase === 'waiting' ? `${sourceName} 等待画面` : status.phase === 'starting' ? `${sourceName} 正在启动` : status.phase === 'error' ? `${sourceName} 投屏错误` : status.phase === 'streaming' ? `${sourceName} 等待首帧或画面中断` : `${sourceName} 投屏已停止`;
  async function toggleFullscreen() { if (api.toggleFullscreen) setFullscreen(await api.toggleFullscreen()); }
  return <main className={`mirror-preview-window ${fullscreen ? 'is-fullscreen' : ''} ${clean ? 'clean-broadcast' : ''} ${float ? 'float-window' : ''}`} style={{ '--mirror-ratio': width / height, '--float-corner-radius': floatRounded ? `${floatCornerRadius}px` : '0px' } as React.CSSProperties}>
    {!clean && !float && <header className="mirror-preview-toolbar"><div className="mirror-preview-title"><AppIcon size={25} /><strong>Controller Mapping</strong><i className={`status-dot ${fresh ? 'on' : ''}`} />{statusText}</div><div className="mirror-preview-actions"><button className="button secondary" disabled={!size[0] || (!fresh && !frozen)} onClick={() => setFrozen(value => !value)}><Icon name={frozen ? 'play' : 'pause'} size={15} />{frozen ? '恢复画面' : '冻结画面'}</button><MirrorAudioToggle api={api} status={status} deviceId={status.selectedDeviceId} source={source} /><button className="button secondary" aria-label={fullscreen ? '退出全屏' : '全屏画面'} onClick={() => void toggleFullscreen()}><Icon name="maximize" size={14} />{fullscreen ? '退出全屏' : '全屏'}</button><button className="icon-button" aria-label="最小化预览" onClick={() => api.minimize()}><Icon name="minus" size={15} /></button><button className="icon-button" aria-label="最大化预览" onClick={() => api.toggleMaximize()}><Icon name="maximize" size={14} /></button><button className="icon-button" aria-label="关闭预览" onClick={() => api.close()}><Icon name="close" size={16} /></button></div></header>}
    <section className="mirror-preview-content" aria-label={`${sourceName} 只读投屏预览`}><div className="mirror-preview-stage" style={{ aspectRatio: `${width} / ${height}` }}><MirrorVideo api={api} status={status} deviceId={status.selectedDeviceId} frozen={frozen} onFrameSize={setSize} onLiveFresh={setLiveFresh} clean={clean || fullscreen || float} onDoubleClick={float ? undefined : () => void toggleFullscreen()} /></div>{!clean && !fullscreen && !float && <footer><span>{status.receiverName || 'Controller Mapping'}</span><span>{status.width > 0 && status.height > 0 ? `${status.width} × ${status.height}` : '等待画面首帧'}</span><span>{fresh ? `画面年龄 ${Math.round(status.frameAgeMs!)} ms` : source === 'usb' ? 'USB 投屏暂无画面帧' : 'AirPlay 暂无画面帧'}</span></footer>}</section>
  </main>;
}
