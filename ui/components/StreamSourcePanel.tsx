import { useEffect, useState } from 'react';
import type { MapperAPI, MirrorSource, MirrorStatus, StreamSourceStatus } from '../types';
import { mirrorSourceName } from '../mirror-source';
import Icon from './Icon';

const initial: StreamSourceStatus = { running: false, url: null, clients: 0, fps: 0, width: 0, height: 0, message: '直播源未开启' };
export default function StreamSourcePanel({ api, mirrorStatus, source: selectedSource }: { api: MapperAPI; mirrorStatus: MirrorStatus; source: MirrorSource }) {
  const [status, setStatus] = useState(initial);
  const [busy, setBusy] = useState(false);
  const [notice, setNotice] = useState('');
  const source = mirrorStatus.running ? mirrorStatus.source ?? 'usb' : selectedSource;
  const sourceName = mirrorSourceName(source);
  const usbAudioUnavailable = source === 'usb';
  useEffect(() => {
    let alive = true;
    api.streamSourceStatus?.().then(value => { if (alive) setStatus(value); }).catch(() => {});
    const off = api.onEvent(event => { if (event.event === 'stream-source-status' && alive) setStatus(event.data as unknown as StreamSourceStatus); });
    return () => { alive = false; off(); };
  }, [api]);
  async function toggle() {
    setBusy(true); setNotice('');
    try {
      const value = status.running ? await api.streamSourceStop?.() : await api.streamSourceStart?.();
      if (value) setStatus(value); else setNotice('请使用新版 Electron 桌面应用。');
    } catch (error) { setNotice(error instanceof Error ? error.message : String(error)); }
    finally { setBusy(false); }
  }
  async function copy() {
    if (!status.url) return;
    try { if (api.copyText) await api.copyText(status.url); else await navigator.clipboard.writeText(status.url); setNotice('地址已复制，可粘贴到直播软件的浏览器源。'); }
    catch { setNotice('复制失败，请手动选择下方地址。'); }
  }
  return <section className="stream-source-panel" aria-label="OBS 直播画面源">
    <div className="mirror-panel-heading"><div><span className="mirror-panel-icon"><Icon name="radio" size={19} /></span><div><h3>OBS / 直播姬画面源</h3><p>输出当前 {sourceName} 投屏的原始画面，不带键位标记和操作面板。</p></div></div><span className="mirror-phase">{status.running ? `${status.clients} 个接收端` : '未开启'}</span></div>
    <div className="stream-source-actions"><button className={`button ${status.running ? 'danger' : 'primary'}`} disabled={busy} onClick={() => void toggle()}><Icon name={status.running ? 'stop' : 'play'} size={15} />{busy ? '正在处理…' : status.running ? '停止直播源' : '开启直播源'}</button><button className="button secondary" onClick={() => api.openBroadcastWindow?.()}><Icon name="maximize" size={15} />干净画面窗口</button><span>{status.message}</span></div>
    {status.running && <div className="stream-source-url"><input readOnly aria-label="直播画面源地址" value={status.url || ''} onFocus={event => event.target.select()} /><button className="button secondary" disabled={!status.url} onClick={() => void copy()}>复制地址</button></div>}
    <p className="stream-source-note">OBS：添加“浏览器”源并粘贴地址，帧率按实际收到的投屏画面设置，画布按画面比例设置。直播姬若没有网页源，可添加“窗口捕获”，选择“Controller Mapping · 直播画面”。直播画面取决于 {sourceName} 投屏是否收到真实帧；原投屏需保持开启。重新开启直播源后，请更新直播软件中的地址。</p>
    <p className="stream-source-note">{usbAudioUnavailable ? 'USB 投屏音频尚未接入，当前画面源不包含 iPad 音频。' : mirrorStatus.source === 'airplay' && mirrorStatus.audioSupported === false ? '当前 AirPlay 投屏后端没有提供音频流。' : 'AirPlay 声音可由直播软件的“应用程序音频捕获”读取；请先在投屏面板取消静音。'}</p>
    {(notice || status.error) && <p className="stream-source-notice" role="status">{status.error || notice}</p>}
  </section>;
}
