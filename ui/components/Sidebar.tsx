import type { Detection, MapperAPI, MirrorStatus } from '../types';
import { hasFreshMirrorFrame, mirrorIndicatorLabel } from '../mirror-source';
import Icon from './Icon';
import AppIcon from './AppIcon';
import ThemeSwitcher from './ThemeSwitcher';

export type Page = 'mapping' | 'devices' | 'logs';
export function Titlebar({ api, preview }: { api: MapperAPI; preview: boolean }) {
  return <div className="titlebar">
    <div className="titlebar-brand"><AppIcon size={24} /><span>Controller Mapping</span></div>
    {preview && <span className="titlebar-mode">设计预览</span>}
    <div className="window-controls"><button aria-label="最小化" onClick={() => api.minimize()}><Icon name="minus" size={15} /></button><button aria-label="最大化" onClick={() => api.toggleMaximize()}><Icon name="maximize" size={13} /></button><button aria-label="关闭窗口" onClick={() => api.close()}><Icon name="close" size={17} /></button></div>
  </div>;
}

interface Props {
  page: Page; setPage: (page: Page) => void; detection: Detection | null; detecting: boolean;
  onDetect: () => void; udid: string; slot: number; version: string; connected: boolean; mirrorStatus: MirrorStatus; mappingRunning: boolean;
}
export default function Sidebar({ page, setPage, detection, detecting, onDetect, udid, slot, version, connected, mirrorStatus, mappingRunning }: Props) {
  const device = detection?.devices.find(item => item.udid === udid);
  const controller = detection?.controllers.find(item => item.index === slot);
  const mirrorLabel = mirrorIndicatorLabel(mirrorStatus);
  return <aside className="sidebar">
    <div className="sidebar-heading">工作空间<span>iPad 手柄映射</span></div>
    <nav aria-label="主导航">
      {([['mapping', 'gamepad', '键位映射'], ['devices', 'ipad', '设备连接'], ['logs', 'activity', '诊断记录']] as const).map(([key, icon, label]) => <button key={key} aria-label={label} className={`nav-item ${page === key ? 'selected' : ''}`} onClick={() => setPage(key)}><Icon name={icon} /><span>{label}</span>{page === key && <span className="nav-active-indicator" />}</button>)}
    </nav>
    <div className="sidebar-spacer" />
    <div className="device-section">
      <div className="rail-heading"><span>当前连接</span></div>
      <button className="rail-device" onClick={() => setPage('devices')} aria-label="查看 iPad 连接"><div className="rail-device-icon"><Icon name="ipad" size={21} /></div><div><strong>{device ? device.ProductType === 'iPad14,1' ? 'iPad mini 6' : device.ProductType || 'iPad' : '未连接 iPad'}</strong><span>{device ? mirrorLabel : '前往连接设备'}</span></div><span className={`status-dot ${hasFreshMirrorFrame(mirrorStatus) ? 'on' : ''}`} /></button>
      <button className="rail-device" onClick={() => setPage('devices')} aria-label="查看手柄连接"><div className="rail-device-icon"><Icon name="gamepad" size={22} /></div><div><strong>{controller || connected ? 'XInput 手柄' : '未连接手柄'}</strong><span>{controller ? `已连接 · 槽位 ${controller.index}` : 'USB / 2.4G'}</span></div><span className={`status-dot ${connected || controller ? 'on' : ''}`} /></button>
    </div>
    <ThemeSwitcher />
    <div className="sidebar-bottom"><Icon name="shield" size={13} /><span>仅保存在本机</span><span className="version">v{version}</span></div>
  </aside>;
}
