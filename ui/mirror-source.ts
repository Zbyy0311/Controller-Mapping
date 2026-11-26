import type { Device, MirrorSource, MirrorStatus } from './types';

export function isUsbDevice(device: Device) {
  return device.connection.toLowerCase().includes('usb');
}

export function mirrorSourceName(source: MirrorSource | undefined) {
  return source === 'airplay' ? 'AirPlay' : 'USB';
}

export function activeMirrorSource(status: MirrorStatus): MirrorSource {
  return status.source ?? 'usb';
}

export function hasFreshMirrorFrame(status: MirrorStatus) {
  return status.phase === 'streaming' && status.frameAgeMs !== null && status.frameAgeMs <= 1500;
}

export function mirrorSourceIdleMessage(source: MirrorSource) {
  return source === 'usb' ? 'USB 投屏尚未启动' : 'AirPlay 接收器尚未启动';
}

export function mirrorIndicatorLabel(status: MirrorStatus) {
  const source = mirrorSourceName(activeMirrorSource(status));
  if (hasFreshMirrorFrame(status)) return `${source} 画面正在接收`;
  if (status.phase === 'starting') return `${source} 正在启动`;
  if (status.phase === 'waiting') return `${source} 会话已建立 · 等待画面帧`;
  if (status.phase === 'streaming') return status.frameAgeMs !== null && status.frameAgeMs > 1500 ? `${source} 画面已中断` : `${source} 等待首帧`;
  if (status.phase === 'error') return `${source} 投屏错误`;
  return '投屏尚未开启';
}
