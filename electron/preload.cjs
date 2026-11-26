'use strict';

const { contextBridge, ipcRenderer } = require('electron');

const invoke = (channel) => (...args) => ipcRenderer.invoke(channel, ...args);
const invokeWithoutArgs = (channel) => () => ipcRenderer.invoke(channel);

const mapper = Object.freeze({
  bootstrap: invoke('mapper:bootstrap'),
  detect: invoke('mapper:detect'),
  controllerState: invoke('mapper:controller-state'),
  validateProfile: invoke('mapper:validate-profile'),
  start: invoke('mapper:start'),
  stop: invoke('mapper:stop'),
  getStatus: invoke('mapper:get-status'),
  capture: invoke('mapper:capture'),
  saveProfile: invoke('mapper:save-profile'),
  loadProfile: invoke('mapper:load-profile'),
  importImage: invoke('mapper:import-image'),
  exportLogs: invoke('mapper:export-logs'),
  mirrorStart: invoke('mapper:mirror-start'),
  mirrorStop: invoke('mapper:mirror-stop'),
  mirrorRestartAirPlay: invoke('mapper:mirror-restart-airplay'),
  mirrorStatus: invoke('mapper:mirror-status'),
  mirrorSelectDevice: invoke('mapper:mirror-select-device'),
  mirrorFrame: invoke('mapper:mirror-frame'),
  mirrorAudio: invoke('mapper:mirror-audio'),
  saveReferenceImage: invoke('mapper:save-reference-image'),
  openMirrorWindow: invoke('mapper:open-mirror-window'),
  openBroadcastWindow: invoke('mapper:open-broadcast-window'),
  openFloatWindow: invoke('mapper:open-float-window'),
  streamSourceStart: invoke('mapper:stream-source-start'),
  streamSourceStop: invoke('mapper:stream-source-stop'),
  streamSourceStatus: invoke('mapper:stream-source-status'),
  copyText: invoke('mapper:copy-text'),
  toggleFullscreen: invokeWithoutArgs('window:toggle-fullscreen'),
  exitFullscreen: invokeWithoutArgs('window:exit-fullscreen'),
  getFullscreen: invokeWithoutArgs('window:get-fullscreen'),
  toggleAlwaysOnTop: invokeWithoutArgs('window:toggle-always-on-top'),
  getAlwaysOnTop: invokeWithoutArgs('window:get-always-on-top'),
  resetTouches: invoke('mapper:reset-touches'),
  minimize: invokeWithoutArgs('window:minimize'),
  toggleMaximize: invokeWithoutArgs('window:toggle-maximize'),
  close: invokeWithoutArgs('window:close'),
  onEvent(callback) {
    if (typeof callback !== 'function') throw new TypeError('onEvent expects a callback function.');
    const listener = (_event, message) => callback(message);
    ipcRenderer.on('mapper:event', listener);
    return () => ipcRenderer.removeListener('mapper:event', listener);
  },
});

contextBridge.exposeInMainWorld('mapper', mapper);
