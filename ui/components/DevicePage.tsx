import { useState } from 'react';
import type { Detection, MapperAPI, MirrorSource, MirrorStatus } from '../types';
import Icon from './Icon';
import MirrorPanel from './MirrorPanel';

interface Props { detection: Detection | null; detecting: boolean; onDetect: () => void; udid: string; setUdid: (value: string) => void; slot: number; setSlot: (value: number) => void; running: boolean; api: MapperAPI; mirrorStatus: MirrorStatus; onMirrorStatus: (status: MirrorStatus) => void }

export default function DevicePage({ detection, udid, setUdid, slot, setSlot, running, api, mirrorStatus, onMirrorStatus }: Props) {
  const [selectedSource, setSelectedSource] = useState<MirrorSource>(mirrorStatus.source ?? 'usb');
  const mirrorSource: MirrorSource = mirrorStatus.running ? mirrorStatus.source ?? 'usb' : selectedSource;
  const devices = detection?.devices ?? [];
  const controllers = detection?.controllers ?? [];
  const deviceErrors = [detection?.backend_error, detection?.device_error, detection?.controller_error].filter((value): value is string => !!value);
  const deviceWarnings = devices.flatMap(device => [
    device.developer_mode === false ? `${device.ProductType ?? '此 iPad'} 尚未开启开发者模式；触摸映射前请在 iPad 设置中开启。` : '',
    device.info_error ? `${device.ProductType ?? '此 iPad'} 设备信息读取失败：${device.info_error}` : '',
  ].filter(Boolean));
  const usbMirrorLocksDevice = mirrorStatus.running && (mirrorStatus.source ?? 'usb') === 'usb';

  return <div className="device-page device-connection-page">
    <MirrorPanel api={api} status={mirrorStatus} onStatus={onMirrorStatus} detection={detection} udid={udid} setUdid={setUdid} mappingRunning={running} source={mirrorSource} onSourceChange={setSelectedSource} />

    {(deviceErrors.length > 0 || deviceWarnings.length > 0) && <div className="device-connection-alerts" role="status" aria-label="设备连接问题">
      {deviceErrors.map((error, index) => <p className="device-detection-error" key={`${index}-${error}`}><Icon name="help" size={15} /><span>{error}</span></p>)}
      {deviceWarnings.map((warning, index) => <p className="device-detection-warning" key={`${index}-${warning}`}><Icon name="help" size={15} /><span>{warning}</span></p>)}
    </div>}

    <section className="controller-connection-panel" aria-label="手柄连接">
      <div className="device-page-toolbar"><h3>手柄连接<span>{controllers.length ? `${controllers.length} 台已检测` : '等待连接'}</span></h3></div>
      <div className="device-list">
        {controllers.length ? controllers.map(controller => <label className="device-row" key={controller.index}>
          {controllers.length > 1 && <input type="radio" name="controller" checked={slot === controller.index} disabled={running} onChange={() => setSlot(controller.index)} />}
          <span className="device-row-icon"><Icon name="gamepad" size={24} /></span>
          <div><strong>XInput 手柄 · 槽位 {controller.index}</strong><span>PC / XInput 模式，可读取双摇杆和按键输入</span></div>
          <span className="device-state good">已检测到</span>
        </label>) : <div className="device-row empty">
          <Icon name="gamepad" size={25} />
          <div><strong>还没有发现手柄</strong><span>将光剑 Plus 切换到 PC / XInput 模式，接入数据线或 2.4G 接收器。</span></div>
        </div>}
      </div>
    </section>

    <details className="device-info-details">
      <summary><span>iPad 设备信息与映射设备选择</span><span>{devices.length ? `${devices.length} 台已检测` : '尚未检测到 iPad'}</span></summary>
      <div className="device-info-content">
        {mirrorSource === 'airplay' && <p className="device-selection-hint">AirPlay 负责画面接收；触摸映射使用一台通过 USB 连接的 iPad。请在下方选择。</p>}
        {devices.length ? devices.map(device => {
          const selectable = mirrorSource === 'airplay' && device.connection.toLowerCase().includes('usb');
          return <label className="device-row" key={device.udid}>
          {selectable ? <input type="radio" name="device" checked={udid === device.udid} disabled={running || usbMirrorLocksDevice} onChange={() => setUdid(device.udid)} /> : mirrorSource === 'usb' && udid === device.udid ? <span className="device-selection-indicator">投屏设备</span> : null}
          <span className="device-row-icon"><Icon name="ipad" size={24} /></span>
          <div><strong>{device.ProductType === 'iPad14,1' ? 'iPad mini 6' : device.ProductType ?? 'Apple 设备'}</strong>
            <span>iPadOS {device.ProductVersion ?? '未知'} · {device.connection} · …{device.udid.slice(-6)}</span>
          </div>
          <span className={`device-state ${device.developer_mode ? 'good' : 'warning'}`}>
            {device.developer_mode ? '开发者模式已开启' : device.native_only ? '映射时检查开发者模式' : '需要开启开发者模式'}
          </span>
        </label>}) : <div className="device-row empty">
          <Icon name="ipad" size={25} />
          <div><strong>{detection ? '还没有发现 iPad' : '尚未检测 iPad'}</strong><span>连接数据线、解锁 iPad，并在提示中选择“信任此电脑”。使用 AirPlay 投屏进行触摸映射时，请在这里选择 USB iPad。</span></div>
        </div>}
        <div className="device-setup-note"><Icon name="help" size={16} /><p>触摸映射需要 USB 连接的 iPad。首次使用时，按 iPad 提示开启开发者模式并完成开发者镜像准备；设备检测到不代表投屏或触摸映射已就绪。</p></div>
      </div>
    </details>
  </div>;
}
