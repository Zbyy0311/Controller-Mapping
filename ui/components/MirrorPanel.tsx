import { useState } from 'react';
import type { Detection, MapperAPI, MirrorQuality, MirrorSource, MirrorStatus } from '../types';
import { hasFreshMirrorFrame, isUsbDevice, mirrorSourceName } from '../mirror-source';
import Icon from './Icon';
import Select from './Select';
import MirrorAudioToggle from './MirrorAudioToggle';
import StreamSourcePanel from './StreamSourcePanel';

interface Props {
  api: MapperAPI; status: MirrorStatus; onStatus: (status: MirrorStatus) => void;
  detection: Detection | null; udid: string; setUdid: (value: string) => void; mappingRunning: boolean;
  source: MirrorSource; onSourceChange: (value: MirrorSource) => void;
}
function phaseName(status: MirrorStatus, source: MirrorSource) {
  if (status.phase === 'starting') return '正在启动';
  if (status.phase === 'waiting') return source === 'usb' ? '等待 USB 画面' : '等待 iPad 投屏';
  if (status.phase === 'streaming' && status.frameAgeMs === null) return '等待首帧';
  if (status.phase === 'streaming' && status.frameAgeMs! > 1500) return '画面中断';
  if (hasFreshMirrorFrame(status)) return '正在接收画面';
  if (status.phase === 'error') return '投屏错误';
  return '已停止';
}
function ageLabel(value: number | null) {
  if (value === null || !Number.isFinite(value)) return '—';
  return value < 1000 ? `${Math.max(0, Math.round(value))} ms` : `${(value / 1000).toFixed(1)} s`;
}

export default function MirrorPanel({ api, status, onStatus, detection, udid, setUdid, mappingRunning, source: selectedSource, onSourceChange }: Props) {
  const [quality, setQuality] = useState<MirrorQuality>(status.quality ?? 'sharp');
  const [busy, setBusy] = useState(false);
  const [restartBusy, setRestartBusy] = useState(false);
  const [actionMessage, setActionMessage] = useState('');
  const source = status.running ? status.source ?? 'usb' : selectedSource;
  const usbDevices = (detection?.devices ?? []).filter(isUsbDevice);
  const selectedUsbDevice = usbDevices.find(device => device.udid === udid) ?? null;
  const usbQuality: MirrorQuality = selectedUsbDevice?.native_only ? 'native' : quality;
  const airplayQuality: Exclude<MirrorQuality, 'native'> = quality === 'native' ? 'sharp' : quality;
  const connected = hasFreshMirrorFrame(status);
  const usbSelectLocked = mappingRunning || (status.running && (status.source ?? 'usb') === 'usb');
  const sourceStatus: MirrorStatus = (status.source ?? 'usb') !== source && !status.running
    ? { ...status, phase: 'idle', running: false, error: undefined }
    : status;
  const backendStatusApplies = (status.source ?? 'usb') === source;
  const nativeCaptureFailed = source === 'usb' && backendStatusApplies && status.quality === 'native' && status.phase === 'error';
  const backendMessage = status.phase === 'idle' || !backendStatusApplies ? '' : status.error || status.message;
  const statusMessage = actionMessage || (status.phase === 'streaming' && status.frameAgeMs === null
    ? '连接已建立，等待后端收到画面首帧…'
    : status.phase === 'streaming' && status.frameAgeMs! > 1500
      ? `画面已中断，最后一帧距今 ${ageLabel(status.frameAgeMs)}`
      : backendMessage || (source === 'usb'
        ? selectedUsbDevice ? 'USB 设备已检测到；投屏尚未开启。' : '未检测到 USB iPad，请连接数据线并重新检测。'
        : 'AirPlay 接收器尚未启动。'));

  async function start() {
    if (!api.mirrorStart) {
      const error = '当前桌面端尚未提供投屏服务。';
      onStatus({ ...status, phase: 'error', running: false, source, error, message: error });
      return;
    }
    if (source === 'usb' && !selectedUsbDevice) {
      setActionMessage(mappingRunning ? '映射运行期间只能使用当前映射 iPad；请先确认它已通过 USB 检测。' : '请先检测并选择一台 USB 连接的 iPad。');
      return;
    }
    setActionMessage(''); setBusy(true);
    try {
      const options = source === 'usb'
        ? { quality: usbQuality, name: 'Controller Mapping', source: 'usb' as const, udid: selectedUsbDevice!.udid }
        : { quality: quality === 'native' ? 'sharp' : quality, name: 'Controller Mapping', source: 'airplay' as const };
      const result = await api.mirrorStart(options);
      onStatus(result);
    } catch (reason) {
      const error = reason instanceof Error ? reason.message : String(reason);
      onStatus({ ...status, phase: 'error', running: false, source, error, message: error });
    } finally { setBusy(false); }
  }
  async function stop() {
    setActionMessage(''); setBusy(true);
    try {
      if (!api.mirrorStop) throw new Error('当前桌面端尚未提供投屏停止服务。');
      onStatus(await api.mirrorStop());
    } catch (reason) {
      const error = reason instanceof Error ? reason.message : String(reason);
      onStatus({ ...status, phase: 'error', running: false, error, message: error });
    } finally { setBusy(false); }
  }
  async function recoverCompatibleUsb() {
    if (busy || restartBusy || mappingRunning || !selectedUsbDevice) return;
    if (!api.mirrorStop || !api.mirrorStart) {
      setActionMessage('当前桌面端尚未提供 USB 投屏服务。');
      return;
    }
    setActionMessage(''); setBusy(true);
    let recoveryStatus = status;
    try {
      // A failed native worker may still be restoring the USB configuration.
      // Wait for the existing stop path before requesting a different source.
      recoveryStatus = await api.mirrorStop();
      onStatus(recoveryStatus);
      if (recoveryStatus.phase === 'error' || recoveryStatus.running) {
        throw new Error(recoveryStatus.error || '原生 USB 尚未完成停止，请等待恢复完成后重试。');
      }
      setQuality('sharp');
      recoveryStatus = { ...recoveryStatus, quality: 'sharp', source: 'usb' };
      onStatus(await api.mirrorStart({ quality: 'sharp', name: 'Controller Mapping', source: 'usb', udid: selectedUsbDevice.udid }));
    } catch (reason) {
      const error = reason instanceof Error ? reason.message : String(reason);
      setActionMessage(error);
      onStatus({ ...recoveryStatus, phase: 'error', source: 'usb', error, message: error });
    } finally { setBusy(false); }
  }
  async function restartAirPlay() {
    if (!api.mirrorRestartAirPlay || busy || restartBusy) {
      if (!api.mirrorRestartAirPlay) setActionMessage('当前桌面端尚未提供 AirPlay 重启服务。');
      return;
    }
    setActionMessage(''); setRestartBusy(true);
    try {
      await api.mirrorRestartAirPlay();
      setActionMessage('AirPlay 接收器和发现广播已重启，请在 iPad 控制中心重新打开“屏幕镜像”列表。');
    } catch (reason) {
      setActionMessage(reason instanceof Error ? reason.message : String(reason));
    } finally { setRestartBusy(false); }
  }
  async function selectAirPlayDevice(id: string) {
    if (!id) return;
    setActionMessage('');
    if (!api.mirrorSelectDevice) { onStatus({ ...status, selectedDeviceId: id }); return; }
    try { onStatus(await api.mirrorSelectDevice(id)); }
    catch (reason) { const error = reason instanceof Error ? reason.message : String(reason); onStatus({ ...status, error, message: error }); }
  }
  function openPreview() {
    if (!api.openMirrorWindow) { setActionMessage('当前桌面端尚未提供独立投屏窗口。'); return; }
    api.openMirrorWindow();
  }

  return <section className="mirror-panel mirror-main-flow" aria-label="USB 与 AirPlay 实时投屏">
    <div className="mirror-panel-heading">
      <div><span className="mirror-panel-icon"><Icon name="radio" size={19} /></span><div><h3>实时投屏</h3></div></div>
      <span className={`mirror-phase ${connected ? 'connected' : sourceStatus.phase === 'error' ? 'failed' : ''}`}><i className={`status-dot ${connected ? 'on' : ''}`} />{phaseName(sourceStatus, source)}</span>
    </div>
    <div className="mirror-source-switch" role="group" aria-label="投屏连接方式">
      <button type="button" className={source === 'usb' ? 'selected' : ''} disabled={mappingRunning || status.running || busy || restartBusy} aria-pressed={source === 'usb'} onClick={() => { onSourceChange('usb'); setActionMessage(''); }}><Icon name="usb" size={15} />USB 数据线</button>
      <button type="button" className={source === 'airplay' ? 'selected' : ''} disabled={mappingRunning || status.running || busy || restartBusy} aria-pressed={source === 'airplay'} onClick={() => { onSourceChange('airplay'); if (quality === 'native') setQuality('sharp'); setActionMessage(''); }}><Icon name="radio" size={15} />AirPlay</button>
    </div>
    <div className="mirror-panel-controls">
      {source === 'airplay'
        ? <label className="mirror-quality"><span>AirPlay 画质</span><Select label="AirPlay 画质" value={airplayQuality} disabled={busy || restartBusy || status.running} onChange={value => setQuality(value as MirrorQuality)} options={[
          { value: 'balanced', label: '均衡', description: '1280×720 @ 30' },
          { value: 'sharp', label: '清晰', description: '1920×1080 @ 60' },
        ]} /></label>
        : <label className="mirror-quality"><span>USB 画质</span><Select label="USB 画质" value={usbQuality} disabled={busy || restartBusy || status.running || mappingRunning || selectedUsbDevice?.native_only === true} onChange={value => setQuality(value as MirrorQuality)} options={[
          { value: 'sharp', label: '清晰优先', description: '原生尺寸' },
          { value: 'balanced', label: '流畅优先', description: '1280 像素上限' },
          { value: 'native', label: '原生采集', description: '实验' },
        ]} />
        </label>}
      <div className="mirror-control-actions">
        {status.running
          ? <button className="button danger" disabled={busy || restartBusy} onClick={() => void stop()}><Icon name="stop" size={15} />{busy ? '正在停止…' : '停止投屏'}</button>
          : <button className="button primary" disabled={busy || restartBusy || (source === 'usb' && (!selectedUsbDevice || (usbQuality === 'native' && mappingRunning)))} onClick={() => void start()}><Icon name="play" size={15} />{busy ? '正在启动…' : '开启投屏'}</button>}
      </div>
    </div>
    {source === 'airplay'
      ? <div className="mirror-device-row"><Icon name="ipad" size={19} /><label><span>AirPlay 接收设备</span><Select label="选择 AirPlay 设备" value={status.selectedDeviceId ?? ''} placeholder={status.devices.length ? '选择接收设备' : status.running ? '等待 iPad 投屏…' : '开启接收器后选择 iPad'} disabled={!status.devices.length || busy || mappingRunning || source !== 'airplay'} onChange={value => void selectAirPlayDevice(value)} options={status.devices.map(device => ({
        value: device.id,
        label: `${device.name} · …${device.id.slice(-6)}`,
        description: [device.productType && `设备 ${device.productType}`, device.osVersion && `系统 ${device.osVersion}`, `ID …${device.id.slice(-6)}`].filter(Boolean).join(' · '),
      }))} /></label>
        <div className="mirror-metrics"><span>接收 FPS <b>{status.running && status.fps > 0 ? status.fps.toFixed(1) : '—'}</b></span><span>画面年龄 <b>{status.phase === 'streaming' ? ageLabel(status.frameAgeMs) : '—'}</b></span><span>分辨率 <b>{status.phase === 'streaming' && status.width && status.height ? `${status.width}×${status.height}` : '—'}</b></span></div></div>
      : <div className="mirror-device-row"><Icon name="ipad" size={19} /><label><span>USB iPad</span><Select label="选择 USB 投屏设备" value={selectedUsbDevice?.udid ?? ''} placeholder={usbDevices.length ? '选择已检测的 USB iPad' : '尚未检测到 USB iPad'} disabled={usbSelectLocked || usbDevices.length === 0} onChange={value => { if (value) { setUdid(value); setActionMessage(''); } }} options={usbDevices.map(device => ({
        value: device.udid,
        label: `${device.ProductType === 'iPad14,1' ? 'iPad mini 6' : device.ProductType ?? 'Apple 设备'} · …${device.udid.slice(-6)}`,
        description: `iPadOS ${device.ProductVersion ?? '版本未知'} · ${device.connection} · …${device.udid.slice(-6)}`,
      }))} /></label>
        <div className="mirror-metrics"><span>接收 FPS <b>{status.running && status.fps > 0 ? status.fps.toFixed(1) : '—'}</b></span><span>画面年龄 <b>{status.phase === 'streaming' ? ageLabel(status.frameAgeMs) : '—'}</b></span><span>分辨率 <b>{status.phase === 'streaming' && status.width && status.height ? `${status.width}×${status.height}` : '—'}</b></span></div></div>}
    {source === 'airplay' && <p className="mirror-mapping-hint">AirPlay 画面与触摸映射分开运行；进行映射时，请在下方设备信息中选择 USB iPad。</p>}
    <div className={`mirror-status-message ${sourceStatus.phase === 'error' && backendStatusApplies ? 'error' : !connected ? 'stale' : ''}`} role="status"><i className={`status-dot ${connected ? 'on' : ''}`} /><span>{statusMessage}</span>{status.running && <small>已收 {status.receivedFrames} 帧 · 跳过旧帧 {status.droppedFrames}</small>}</div>
    {nativeCaptureFailed && !selectedUsbDevice?.native_only && <div className="mirror-recovery-action"><button type="button" className="button secondary" disabled={busy || restartBusy || mappingRunning || !selectedUsbDevice} onClick={() => void recoverCompatibleUsb()}><Icon name="usb" size={15} />{busy ? '正在恢复 USB…' : '改用兼容 USB（清晰优先）'}</button></div>}
    <details className="mirror-options-details">
      <summary>直播源、预览与连接帮助</summary>
      <div className="mirror-options-content">
        <div className="mirror-secondary-actions">
          <button type="button" className="button secondary" disabled={busy || restartBusy} onClick={openPreview}><Icon name="maximize" size={15} />独立预览窗口</button>
          {source === 'airplay' && <button type="button" className="button secondary" disabled={busy || restartBusy} onClick={() => void restartAirPlay()}><Icon name="radio" size={15} />{restartBusy ? '正在重启 AirPlay…' : '重启 AirPlay'}</button>}
          {source === 'airplay' && api.mirrorAudio && status.audioSupported !== false && <MirrorAudioToggle api={api} status={status} deviceId={status.selectedDeviceId} source={source} compact />}
        </div>
        <StreamSourcePanel api={api} mirrorStatus={status} source={source} />
        <div className="mirror-guide"><Icon name="help" size={18} /><div>{source === 'usb'
          ? <><strong>USB 连接说明</strong><p>解锁 iPad 并在提示中信任此电脑；设备检测到还不代表正在接收画面，状态显示“正在接收画面”才表示收到新帧。USB 投屏不需要打开“屏幕镜像”或连接同一局域网。</p><p>原生采集使用 QuickTime USB 链路，启停时设备可能短暂重新连接；失败时可改用兼容 USB。映射运行时不能切换原生采集，程序不会自动安装驱动。</p></>
          : <><strong>AirPlay 连接说明</strong><p>确认 iPad 与电脑连接到同一 Wi-Fi / 局域网。在 iPad 控制中心打开“屏幕镜像”，选择 Controller Mapping。若列表未出现，请检查两端子网、访客网络、VPN 与路由器客户端隔离设置。</p></>}</div></div>
      </div>
    </details>
  </section>;
}
