import profile from '../profiles/nba2k-allstar-mini6-controller-layout.json';
import { idleMirrorStatus, neutralInput, type MapperAPI, type MirrorStatus, type Profile } from './types';

// Browser-only design preview. Hardware actions are explicitly unavailable.
export function previewAPI(): MapperAPI {
  let current = structuredClone(profile) as unknown as Profile;
  let mirror = structuredClone(idleMirrorStatus);
  return {
    async bootstrap() { return { profile: current, referenceImage: { dataUrl: './assets/controller-reference.png', width: 2266, height: 1488 }, version: '0.5.19' }; },
    async detect() { return { controllers: [], devices: [], backend_api: false }; },
    async controllerState() { return neutralInput; },
    async validateProfile(value) { return value; },
    async start() { throw new Error('浏览器预览无法连接手柄，请使用 Electron 桌面应用。'); },
    async stop() { return { running: false, phase: 'idle' }; },
    async getStatus() { return { running: false, phase: 'idle' }; },
    async capture() { throw new Error('读取 iPad 画面需要打开 Electron 桌面应用。'); },
    async saveProfile(value) { current = value; return { profile: value, path: '浏览器会话' }; },
    async loadProfile() { return null; },
    async importImage() { return null; },
    async exportLogs() { return null; },
    async mirrorStart({ quality, name, source = 'usb' }) {
      const sourceLabel = source === 'usb' ? 'USB 投屏' : 'AirPlay 接收器';
      const error = `浏览器预览无法启动${sourceLabel}；请使用 Electron 桌面应用。`;
      mirror = { ...structuredClone(idleMirrorStatus), phase: 'error', running: false, source, audioSupported: source === 'usb' ? false : undefined, quality, receiverName: name || 'Controller Mapping', message: error, error };
      return structuredClone(mirror);
    },
    async mirrorStop() {
      const source = mirror.source ?? 'usb';
      const error = `浏览器预览无法控制${source === 'usb' ? 'USB 投屏' : 'AirPlay 接收器'}；请使用 Electron 桌面应用。`;
      mirror = { ...mirror, phase: 'error', running: false, message: error, error };
      return structuredClone(mirror);
    },
    async mirrorRestartAirPlay() {
      throw new Error('浏览器预览无法重启 AirPlay 接收器；请使用 Electron 桌面应用。');
    },
    async mirrorStatus() { return structuredClone(mirror) as MirrorStatus; },
    async mirrorSelectDevice(_id) { throw new Error('浏览器预览无法选择投屏设备；请使用 Electron 桌面应用。'); },
    async mirrorFrame() { return null; },
    async saveReferenceImage(image) { return image; },
    openMirrorWindow() {},
    openFloatWindow() {},
    onEvent() { return () => {}; },
    minimize() {}, toggleMaximize() {}, close() {},
  };
}
