'use strict';

const { app, BrowserWindow, clipboard, dialog, globalShortcut, ipcMain, Menu, powerMonitor, screen } = require('electron');
const fs = require('node:fs');
const fsp = require('node:fs/promises');
const path = require('node:path');
const { spawn } = require('node:child_process');
const { randomUUID } = require('node:crypto');
const { pathToFileURL } = require('node:url');
const { BackendClient, BackendRpcError } = require('./backend-client.cjs');
const { imageSize } = require('image-size');
const { migrateRightStickPress } = require('./profile-migration.cjs');
const { MirrorClient } = require('./mirror-client.cjs');
const { UsbMirrorClient } = require('./usb-mirror-client.cjs');
const { MirrorRouter } = require('./mirror-router.cjs');
const { LocalStreamSource } = require('./stream-source.cjs');
const {
  DEFAULT_FLOAT_WINDOW_SETTINGS,
  FLOAT_CORNER_RADII,
  FLOAT_OPACITY_PRESETS,
  normalizeFloatWindowSettings,
  readFloatWindowSettings,
  writeFloatWindowSettings,
} = require('./float-window-settings.cjs');

const APP_NAME = 'Controller Mapping';
const APP_VERSION = '0.5.19';
const MAX_IMAGE_BYTES = 20 * 1024 * 1024;
const MAX_EXPORT_BYTES = 4 * 1024 * 1024;
const MAX_LOG_BYTES = 2 * 1024 * 1024;
const CSP = process.env.VITE_DEV_SERVER_URL
  ? "default-src 'self'; script-src 'self' 'unsafe-eval' 'unsafe-inline'; style-src 'self' 'unsafe-inline'; img-src 'self' data: blob:; font-src 'self' data:; connect-src 'self' ws://localhost:* ws://127.0.0.1:* ws://[::1]:* wss://localhost:* wss://127.0.0.1:* wss://[::1]:*; object-src 'none'; base-uri 'none'; form-action 'none'; frame-src 'none';"
  : "default-src 'self'; script-src 'self'; style-src 'self' 'unsafe-inline'; img-src 'self' data: blob:; font-src 'self' data:; connect-src 'self'; object-src 'none'; base-uri 'none'; form-action 'none'; frame-src 'none';";

let mainWindow = null;
let mirrorWindow = null;
let broadcastWindow = null;
let floatWindow = null;
let floatSettings = { ...DEFAULT_FLOAT_WINDOW_SETTINGS };
let floatBounds = null;
let streamSource = null;
let mirror = null;
let backend = null;
let backendProcessSnapshot = null;
let hasSingleInstanceLock = false;
const backendProcessSnapshots = [];
let smokeDialogStub = null;
let isClosing = false;
let closePromise = null;
let queuedEvents = [];
let logWrite = Promise.resolve();
let allowWindowClose = false;
let readyToCloseWindow = false;
let handlersRegistered = false;
let backendShutdownPromise = null;

const configuredUserDataDir = process.env.MAPPER_USER_DATA_DIR;
app.setName(APP_NAME);
const defaultUserDataDir = app.getPath('userData');
if (configuredUserDataDir && configuredUserDataDir.trim()) {
  const isolatedUserDataDir = path.resolve(configuredUserDataDir);
  fs.mkdirSync(isolatedUserDataDir, { recursive: true });
  app.setPath('userData', isolatedUserDataDir);
}

if (process.env.MAPPER_SMOKE_TEST === '1') {
  Object.defineProperty(globalThis, '__controllerMappingSmoke', {
    configurable: false,
    enumerable: false,
    writable: false,
    value: Object.freeze({
      getBackendPid: () => backend && !backend.closed ? backend.child.pid ?? null : null,
      getMirrorStatus: () => mirror?.getStatus() ?? null,
      getUserDataPath: () => app.getPath('userData'),
      getBackendSnapshot: () => backendProcessSnapshot && { ...backendProcessSnapshot },
      getBackendSnapshots: () => backendProcessSnapshots.map((snapshot) => ({ ...snapshot })),
      getWindowIdentity: () => mainWindow && !mainWindow.isDestroyed()
        ? { windowId: mainWindow.id, webContentsId: mainWindow.webContents.id }
        : null,
      getDefaultUserDataPath: () => defaultUserDataDir,
      hasSingleInstanceLock: () => hasSingleInstanceLock,
      setDialogPaths: ({ windowId, webContentsId, openPaths, savePath }) => {
        if (!mainWindow || mainWindow.isDestroyed() ||
            windowId !== mainWindow.id || webContentsId !== mainWindow.webContents.id) {
          throw new Error('Smoke dialog stub can only be assigned to the current application window.');
        }
        if (!Array.isArray(openPaths) || openPaths.some((item) => typeof item !== 'string') || typeof savePath !== 'string') {
          throw new TypeError('Smoke dialog paths are invalid.');
        }
        const token = randomUUID();
        smokeDialogStub = { token, windowId, webContentsId, openPaths: [...openPaths], savePath };
        return token;
      },
    }),
  });
}

hasSingleInstanceLock = app.requestSingleInstanceLock();
if (!hasSingleInstanceLock) {
  app.quit();
} else {
  app.on('second-instance', () => {
    if (mainWindow && !mainWindow.isDestroyed()) {
      if (mainWindow.isMinimized()) mainWindow.restore();
      mainWindow.focus();
      emitEvent('toast', { message: `${APP_NAME} 已在运行。` });
    }
  });
  app.whenReady().then(onReady).catch((error) => {
    appendLog(`startup error: ${error.stack || error.message}\n`);
    emitEvent('error', { message: `应用启动失败：${error.message}` });
    shutdownApp();
  });
  app.on('before-quit', (event) => {
    if (allowWindowClose) return;
    event.preventDefault();
    shutdownApp();
  });
  app.on('will-quit', () => globalShortcut.unregisterAll());
}

async function onReady() {
  registerIpcHandlers();
  startBackend();
  mirror = new MirrorRouter({
    airplay: new MirrorClient({ runtimeDir: path.join(app.isPackaged ? process.resourcesPath : appRoot(), app.isPackaged ? 'mirror-runtime' : 'vendor/iphonemirror') }),
    usb: new UsbMirrorClient({ request: (method, params, options) => requireBackend().request(method, params, options) }),
  });
  mirror.on('status', status => emitEvent('mirror-status', status));
  mirror.on('log', value => appendLog(`[mirror] ${typeof value === 'string' ? value : JSON.stringify(value)}\n`));
  streamSource = new LocalStreamSource({ mirrorClient: mirror });
  streamSource.on('status', status => emitEvent('stream-source-status', status));
  await createMainWindow();
  const registered = globalShortcut.register('F8', () => {
    requestStopAndNotify('F8');
  });
  const recoveryRegistered = globalShortcut.register('F7', () => {
    if (isClosing || !backend || backend.closed) return;
    const client = backend;
    client.request('status', {}, { timeoutMs: 3000 }).then(status => {
      if (status.phase !== 'running') return { requested: false };
      return client.request('reset_touches', {}, { timeoutMs: 3000 });
    }).then(result => {
      if (result.requested) emitEvent('toast', { message: '已请求重建触点，保持当前摇杆输入即可。' });
    }).catch(error => emitEvent('toast', { message: `重建触点失败：${error.message}`, error: true }));
  });
  for (const eventName of ['suspend', 'lock-screen']) {
    powerMonitor.on(eventName, () => requestStopAndNotify(eventName === 'suspend' ? '系统挂起' : '屏幕锁定'));
  }
  if (!registered) emitEvent('backend-error', { message: '无法注册 F8 全局停止快捷键。', code: 'F8_REGISTER_FAILED' });
  if (!recoveryRegistered) emitEvent('toast', { message: 'F7 恢复快捷键被占用，可使用“重建触点”按钮。', error: true });
}

function stopStatusNotice(status) {
  const error = status && status.error;
  const sessionWarning = status && status.sessionWarning;
  if (error) {
    const detail = typeof error === 'string' ? error : error.message || error.code || '未知后端错误';
    return { message: `停止未确认：${detail}。触点释放状态未知。`, error: true };
  }
  if (sessionWarning) {
    const detail = typeof sessionWarning === 'string' ? sessionWarning : '运行会话需要检查';
    return { message: `停止未确认：${detail}。`, error: true };
  }
  if (status && (status.running || status.phase === 'connecting' || status.phase === 'stopping')) {
    return { message: '停止请求已发送，后端仍报告会话未结束；触点释放尚未确认。', error: true };
  }
  if (status && status.phase === 'idle' && status.running === false && status.releaseSucceeded === false) {
    return { message: '映射已停止，但触点释放失败，请检查 iPad。', error: true };
  }
  if (status && status.phase === 'idle' && status.running === false && status.releaseSucceeded === true) {
    return { message: '映射已停止，触点已释放。', error: false };
  }
  if (status && status.phase === 'idle' && status.running === false) {
    return { message: '后端报告映射已停止，但触点释放状态未确认。', error: true };
  }
  return { message: '停止未确认；后端状态不可用，触点释放状态未知。', error: true };
}

function requestStopAndNotify(reason) {
  if (isClosing) return;
  const client = backend;
  if (!client || client.dead || client.closed) {
    emitEvent('toast', { message: `${reason}：后端不可用，无法确认映射已停止或触点已释放。`, error: true });
    return;
  }
  client.stop({ timeoutMs: 8000 }).then(
    (status) => {
      const notice = stopStatusNotice(status);
      emitEvent('toast', { message: `${reason}：${notice.message}`, error: notice.error });
    },
    (error) => emitEvent('toast', { message: `${reason}：停止未确认（${error.message}），触点释放状态未知。`, error: true }),
  );
}

function appRoot() {
  return app.isPackaged ? app.getAppPath() : path.resolve(__dirname, '..');
}

function rendererEntry() {
  if (process.env.VITE_DEV_SERVER_URL) return process.env.VITE_DEV_SERVER_URL;
  return pathToFileURL(path.join(appRoot(), 'dist', 'index.html')).href;
}

function appIconPath() {
  return path.join(appRoot(), 'dist', 'assets', 'icon.png');
}

function allowedRendererSearch(search) {
  return ['', '?view=mirror', '?view=mirror&clean=1', '?view=mirror&float=1'].includes(search)
    || /^\?view=mirror&float=1&rounded=[01]&radius=(8|12|16|20|24)$/.test(search);
}

function allowedRendererUrl(rawUrl) {
  const expected = rendererEntry();
  try {
    const actualUrl = new URL(rawUrl);
    const expectedUrl = new URL(expected);
    if (expectedUrl.protocol === 'file:') {
      if (actualUrl.protocol !== 'file:' || actualUrl.host !== '' || !allowedRendererSearch(actualUrl.search)) return false;
      const actualPath = decodeURIComponent(actualUrl.pathname).replace(/^\/(\w:)/, '$1');
      const expectedPath = decodeURIComponent(expectedUrl.pathname).replace(/^\/(\w:)/, '$1');
      const left = path.resolve(actualPath);
      const right = path.resolve(expectedPath);
      return process.platform === 'win32' ? left.toLowerCase() === right.toLowerCase() : left === right;
    }
    return actualUrl.origin === expectedUrl.origin && actualUrl.pathname === expectedUrl.pathname && allowedRendererSearch(actualUrl.search);
  } catch {
    return false;
  }
}

async function createMainWindow() {
  const devUrl = process.env.VITE_DEV_SERVER_URL;
  if (!devUrl && !fs.existsSync(path.join(appRoot(), 'dist', 'index.html'))) {
    throw new Error('Renderer build was not found at dist/index.html.');
  }
  if (devUrl) {
    const parsed = new URL(devUrl);
    if (!['http:', 'https:'].includes(parsed.protocol) || parsed.username || parsed.password) {
      throw new Error('VITE_DEV_SERVER_URL must be a local HTTP or HTTPS URL.');
    }
    if (!['localhost', '127.0.0.1', '[::1]'].includes(parsed.hostname)) {
      throw new Error('VITE_DEV_SERVER_URL must use a loopback host.');
    }
  }

  mainWindow = new BrowserWindow({
    title: APP_NAME,
    icon: appIconPath(),
    width: 1440,
    height: 920,
    minWidth: 1180,
    minHeight: 760,
    show: false,
    frame: false,
    backgroundColor: '#f5f5f7',
    webPreferences: {
      preload: path.join(__dirname, 'preload.cjs'),
      sandbox: true,
      contextIsolation: true,
      nodeIntegration: false,
      webSecurity: true,
      allowRunningInsecureContent: false,
      backgroundThrottling: false,
    },
  });

  mainWindow.webContents.setWindowOpenHandler(() => ({ action: 'deny' }));
  bindFullscreenKeys(mainWindow);
  mainWindow.webContents.on('will-navigate', (event, url) => {
    if (!allowedRendererUrl(url)) event.preventDefault();
  });
  mainWindow.webContents.session.webRequest.onHeadersReceived((details, callback) => {
    const responseHeaders = { ...details.responseHeaders };
    for (const key of Object.keys(responseHeaders)) {
      if (key.toLowerCase() === 'content-security-policy') delete responseHeaders[key];
    }
    responseHeaders['Content-Security-Policy'] = [CSP];
    callback({ responseHeaders });
  });
  mainWindow.on('close', (event) => {
    if (readyToCloseWindow) return;
    event.preventDefault();
    if (!isClosing) shutdownApp();
  });
  mainWindow.once('ready-to-show', () => mainWindow && mainWindow.show());
  mainWindow.on('closed', () => { mainWindow = null; });
  mainWindow.webContents.on('did-finish-load', flushQueuedEvents);
  await mainWindow.loadURL(rendererEntry());
}

async function openMirrorWindow(clean = false) {
  if (clean) return openBroadcastWindow();
  if (mirrorWindow && !mirrorWindow.isDestroyed()) {
    if (mirrorWindow.isMinimized()) mirrorWindow.restore();
    mirrorWindow.show(); mirrorWindow.focus(); return;
  }
  mirrorWindow = new BrowserWindow({
    title: `${APP_NAME} · 实时预览`, width: 1060, height: 760, minWidth: 520, minHeight: 420,
    icon: appIconPath(),
    frame: false, backgroundColor: '#101318', show: false,
    webPreferences: { preload: path.join(__dirname, 'preload.cjs'), sandbox: true, contextIsolation: true, nodeIntegration: false, webSecurity: true, backgroundThrottling: false },
  });
  const preview = mirrorWindow;
  preview.on('page-title-updated', event => event.preventDefault());
  bindFullscreenKeys(preview);
  preview.webContents.setWindowOpenHandler(() => ({ action: 'deny' }));
  preview.webContents.on('will-navigate', (event, url) => { if (!allowedRendererUrl(url)) event.preventDefault(); });
  preview.once('ready-to-show', () => { if (!preview.isDestroyed()) preview.show(); });
  preview.on('closed', () => { if (mirrorWindow === preview) mirrorWindow = null; });
  const entry = new URL(rendererEntry()); entry.search = '?view=mirror';
  await preview.loadURL(entry.href);
}

async function openBroadcastWindow() {
  if (broadcastWindow && !broadcastWindow.isDestroyed()) { broadcastWindow.show(); broadcastWindow.focus(); return; }
  const preview = new BrowserWindow({
    title: 'Controller Mapping · 直播画面', width: 1060, height: 700, minWidth: 320, minHeight: 240,
    icon: appIconPath(),
    frame: false, backgroundColor: '#000000', show: false,
    webPreferences: { preload: path.join(__dirname, 'preload.cjs'), sandbox: true, contextIsolation: true, nodeIntegration: false, webSecurity: true, backgroundThrottling: false },
  });
  broadcastWindow = preview;
  preview.on('page-title-updated', event => event.preventDefault());
  bindFullscreenKeys(preview);
  preview.webContents.setWindowOpenHandler(() => ({ action: 'deny' }));
  preview.webContents.on('will-navigate', (event, url) => { if (!allowedRendererUrl(url)) event.preventDefault(); });
  preview.once('ready-to-show', () => { if (!preview.isDestroyed()) preview.show(); });
  preview.on('closed', () => { if (broadcastWindow === preview) broadcastWindow = null; });
  const entry = new URL(rendererEntry()); entry.search = '?view=mirror&clean=1';
  await preview.loadURL(entry.href);
}

async function openFloatWindow() {
  // This existing IPC entrypoint is the main toolbar's open/close toggle.
  if (floatWindow && !floatWindow.isDestroyed()) {
    floatWindow.close();
    return;
  }
  const settingsPath = path.join(app.getPath('userData'), 'float-window-settings.json');
  try {
    floatSettings = readFloatWindowSettings(settingsPath);
  } catch (error) {
    floatSettings = { ...DEFAULT_FLOAT_WINDOW_SETTINGS };
    void appendLog(`floating window settings read failed (${settingsPath}): ${error.stack || error.message}\n`);
  }
  const preview = new BrowserWindow({
    title: `${APP_NAME} · 悬浮窗`, ...(floatBounds || { width: floatSettings.width, height: floatSettings.height }),
    icon: appIconPath(),
    minWidth: 260, minHeight: 180,
    frame: false, thickFrame: false, roundedCorners: false, hasShadow: false,
    transparent: true, backgroundColor: '#00000000', show: false,
    alwaysOnTop: floatSettings.alwaysOnTop, resizable: true, maximizable: false, fullscreenable: false,
    webPreferences: { preload: path.join(__dirname, 'preload.cjs'), sandbox: true, contextIsolation: true, nodeIntegration: false, webSecurity: true, backgroundThrottling: false },
  });
  floatWindow = preview;
  let closing = false;
  emitEvent('float-window-state', { open: true });
  const reportWindowError = (operation, error) => {
    void appendLog(`floating window ${operation} failed: ${error.stack || error.message || String(error)}\n`);
  };
  // The default always-on-top level is not applied on Windows in this Electron
  // build; an explicit level keeps the floating window above the game window.
  try { preview.setAlwaysOnTop(floatSettings.alwaysOnTop, 'screen-saver'); }
  catch (error) {
    reportWindowError('always-on-top apply', error);
    floatSettings.alwaysOnTop = preview.isAlwaysOnTop();
  }
  try { preview.setOpacity(floatSettings.opacity); }
  catch (error) {
    reportWindowError('opacity apply', error);
    floatSettings.opacity = preview.getOpacity();
  }
  const persistCurrentSettings = () => {
    if (preview.isDestroyed()) return;
    try {
      const bounds = preview.getBounds();
      floatSettings = normalizeFloatWindowSettings({
        ...floatSettings,
        alwaysOnTop: preview.isAlwaysOnTop(),
        width: bounds.width,
        height: bounds.height,
      });
      writeFloatWindowSettings(settingsPath, floatSettings);
    } catch (error) { reportWindowError('settings save', error); }
  };
  const publishFloatSettings = () => {
    if (preview.isDestroyed() || preview.webContents.isDestroyed()) return;
    preview.webContents.send('mapper:event', {
      event: 'float-window-settings',
      data: { rounded: floatSettings.rounded, cornerRadius: floatSettings.cornerRadius },
    });
  };
  const applySettings = (patch) => {
    let next = normalizeFloatWindowSettings({ ...floatSettings, ...patch });
    if (Object.prototype.hasOwnProperty.call(patch, 'alwaysOnTop')) {
      try { preview.setAlwaysOnTop(next.alwaysOnTop, 'screen-saver'); }
      catch (error) { reportWindowError('always-on-top apply', error); next.alwaysOnTop = preview.isAlwaysOnTop(); }
    }
    if (Object.prototype.hasOwnProperty.call(patch, 'opacity')) {
      try { preview.setOpacity(next.opacity); }
      catch (error) { reportWindowError('opacity apply', error); next.opacity = preview.getOpacity(); }
    }
    floatSettings = normalizeFloatWindowSettings(next);
    publishFloatSettings();
    persistCurrentSettings();
  };
  // Without a native frame, keep the video ratio and expose window properties
  // in the native context menu instead of drawing controls over the picture.
  let videoRatio = 0;
  const resizeVideo = (requestedWidth) => {
    if (preview.isDestroyed()) return;
    try {
      const ratio = videoRatio || 16 / 9;
      const bounds = preview.getBounds();
      const area = screen.getDisplayMatching(bounds).workArea;
      const maxWidth = Math.min(area.width, Math.floor(area.height * ratio));
      const minWidth = Math.min(maxWidth, Math.max(260, Math.ceil(180 * ratio)));
      const width = Math.max(minWidth, Math.min(maxWidth, Math.round(requestedWidth)));
      const height = Math.round(width / ratio);
      preview.setMinimumSize(Math.min(260, width), Math.min(180, height));
      preview.setBounds({
        x: Math.max(area.x, Math.min(bounds.x, area.x + area.width - width)),
        y: Math.max(area.y, Math.min(bounds.y, area.y + area.height - height)),
        width, height,
      });
    } catch (error) { reportWindowError('resize', error); }
  };
  const fitVideo = (status) => {
    if (preview.isDestroyed()) return;
    try {
      const ratio = Number.isFinite(status?.width) && Number.isFinite(status?.height) && status.width > 0 && status.height > 0
        ? status.width / status.height : videoRatio || 16 / 9;
      if (Math.abs(ratio - videoRatio) < 0.00001) return;
      const width = preview.getBounds().width;
      videoRatio = ratio;
      preview.setAspectRatio(ratio);
      resizeVideo(width);
    } catch (error) { reportWindowError('video ratio update', error); }
  };
  fitVideo(mirror?.getStatus());
  mirror?.on('status', fitVideo);
  const showMenu = () => {
    if (preview.isDestroyed()) return;
    const sizePreset = (label, width) => ({
      label,
      type: 'radio',
      checked: Math.abs(preview.getBounds().width - width) < 8,
      click: () => { resizeVideo(width); persistCurrentSettings(); },
    });
    Menu.buildFromTemplate([
      { label: '始终置顶', type: 'checkbox', checked: preview.isAlwaysOnTop(), click: () => {
        applySettings({ alwaysOnTop: !preview.isAlwaysOnTop() });
      } },
      { label: '圆角', type: 'checkbox', checked: floatSettings.rounded, click: () => {
        applySettings({ rounded: !floatSettings.rounded });
      } },
      { label: '圆角大小', submenu: FLOAT_CORNER_RADII.map(radius => ({
        label: `${radius} px`, type: 'radio', checked: floatSettings.cornerRadius === radius,
        click: () => applySettings({ cornerRadius: radius }),
      })) },
      { label: '透明度', submenu: FLOAT_OPACITY_PRESETS.map(opacity => ({
        label: `${Math.round(opacity * 100)}%`, type: 'radio', checked: floatSettings.opacity === opacity,
        click: () => applySettings({ opacity }),
      })) },
      { label: '窗口大小', submenu: [
        sizePreset('小 · 360 px宽', 360),
        sizePreset('恢复默认大小 · 480 px宽', 480),
        sizePreset('大 · 640 px宽', 640),
        sizePreset('超大 · 800 px宽', 800),
        { type: 'separator' },
        { label: '放大 20%', click: () => { resizeVideo(preview.getBounds().width * 1.2); persistCurrentSettings(); } },
        { label: '缩小 20%', click: () => { resizeVideo(preview.getBounds().width / 1.2); persistCurrentSettings(); } },
      ] },
      { type: 'separator' },
      { label: '关闭悬浮窗', accelerator: 'Esc', click: () => preview.close() },
    ]).popup({ window: preview });
  };
  preview.on('system-context-menu', (event) => { event.preventDefault(); showMenu(); });
  preview.webContents.on('context-menu', showMenu);
  preview.webContents.on('before-input-event', (event, input) => {
    if (input.type === 'keyDown' && input.key === 'Escape') { event.preventDefault(); preview.close(); }
  });
  preview.on('page-title-updated', event => event.preventDefault());
  preview.webContents.setWindowOpenHandler(() => ({ action: 'deny' }));
  preview.webContents.on('will-navigate', (event, url) => { if (!allowedRendererUrl(url)) event.preventDefault(); });
  preview.once('ready-to-show', () => { if (!preview.isDestroyed()) preview.show(); });
  preview.on('close', () => {
    closing = true;
    floatBounds = preview.getBounds();
    persistCurrentSettings();
  });
  preview.on('closed', () => {
    mirror?.removeListener('status', fitVideo);
    if (floatWindow === preview) {
      floatWindow = null;
      emitEvent('float-window-state', { open: false });
    }
  });
  const entry = new URL(rendererEntry());
  entry.search = new URLSearchParams({
    view: 'mirror',
    float: '1',
    rounded: floatSettings.rounded ? '1' : '0',
    radius: String(floatSettings.cornerRadius),
  }).toString();
  try { await preview.loadURL(entry.href); }
  catch (error) {
    if (closing || preview.isDestroyed()) return;
    reportWindowError('renderer load', error);
    if (!preview.isDestroyed()) preview.close();
    throw error;
  }
}

function bindFullscreenKeys(window) {
  const send = () => { if (!window.isDestroyed()) window.webContents.send('mapper:event', { event: 'fullscreen', data: { fullscreen: window.isFullScreen() } }); };
  window.on('enter-full-screen', send); window.on('leave-full-screen', send);
  window.webContents.on('before-input-event', (event, input) => {
    if (input.type !== 'keyDown' || input.isAutoRepeat) return;
    if (input.key === 'F11') { event.preventDefault(); window.setFullScreen(!window.isFullScreen()); }
    else if (input.key === 'Escape' && window.isFullScreen()) { event.preventDefault(); window.setFullScreen(false); }
  });
}

function startBackend() {
  if (backend || isClosing) return backend;
  const packaged = app.isPackaged;
  const executable = path.join(process.resourcesPath, 'backend', 'mapper-backend.exe');
  const cwd = packaged ? path.dirname(executable) : appRoot();
  const python = process.platform === 'win32'
    ? path.join(appRoot(), '.venv', 'Scripts', 'python.exe')
    : path.join(appRoot(), '.venv', 'bin', 'python');
  const command = packaged ? executable : python;
  const args = packaged ? [] : ['-u', '-m', 'controller_mapper.service'];
  if (packaged && !fs.existsSync(command)) {
    queueEvent('backend-error', { message: `未找到打包的后端：${command}`, code: 'BACKEND_NOT_FOUND' });
    return null;
  }
  if (!packaged && !fs.existsSync(command)) {
    queueEvent('backend-error', { message: `未找到开发环境 Python：${command}`, code: 'PYTHON_NOT_FOUND' });
    return null;
  }

  let child;
  try {
    child = spawn(command, args, {
      cwd,
      windowsHide: true,
      stdio: ['pipe', 'pipe', 'pipe'],
      env: {
        ...process.env,
        PYTHONPATH: [path.join(appRoot(), 'src'), process.env.PYTHONPATH].filter(Boolean).join(path.delimiter),
        PYTHONUNBUFFERED: '1',
        PYTHONIOENCODING: 'utf-8',
        PYTHONUTF8: '1',
      },
    });
    backendProcessSnapshot = {
      pid: child.pid ?? null,
      startedAt: new Date().toISOString(),
      exitCode: null,
      signal: null,
      killed: false,
      exited: false,
      stdoutTail: '',
      stderrTail: '',
    };
    const processSnapshot = backendProcessSnapshot;
    backendProcessSnapshots.push(processSnapshot);
    child.stdout.on('data', (chunk) => {
      processSnapshot.stdoutTail = appendTail(processSnapshot.stdoutTail, chunk, 4096);
    });
    child.stderr.on('data', (chunk) => {
      processSnapshot.stderrTail = appendTail(processSnapshot.stderrTail, chunk, 4096);
    });
    child.on('exit', (code, signal) => {
      processSnapshot.exitCode = code;
      processSnapshot.signal = signal;
      processSnapshot.killed = child.killed;
    });
    child.on('close', (code, signal) => {
      processSnapshot.exitCode = code;
      processSnapshot.signal = signal;
      processSnapshot.killed = child.killed;
      processSnapshot.exited = true;
      if (process.env.MAPPER_SMOKE_TEST === '1') {
        const record = JSON.stringify(processSnapshot);
        console.log(`MAPPER_SMOKE_BACKEND_EXIT ${record}`);
        try {
          const directory = path.join(app.getPath('userData'), 'logs');
          fs.mkdirSync(directory, { recursive: true });
          fs.appendFileSync(path.join(directory, 'backend-process-smoke.jsonl'), `${record}\n`, 'utf8');
        } catch (error) {
          console.error(`MAPPER_SMOKE_RECEIPT_ERROR ${error.message}`);
        }
      }
    });
    const client = new BackendClient(child);
    backend = client;
    client.on('notification', (notification) => {
      if (typeof notification.event === 'string') emitEvent(notification.event, notification.data);
    });
    client.on('backend-error', (error) => {
      appendLog(`backend protocol error: ${error.code}: ${error.message}\n`);
      emitEvent('backend-error', error);
    });
    client.on('backend-exit', (details) => {
      const exitDetails = { ...details, pid: processSnapshot.pid };
      appendLog(`backend exited: ${JSON.stringify(exitDetails)}\n`);
      if (backend === client) backend = null;
      emitEvent('backend-exit', exitDetails);
    });
    client.on('log', ({ text }) => appendLog(text));
    return client;
  } catch (error) {
    appendLog(`backend spawn error: ${error.stack || error.message}\n`);
    emitEvent('backend-error', { message: `启动后端失败：${error.message}`, code: 'BACKEND_SPAWN_ERROR' });
    return null;
  }
}

function queueEvent(event, data) {
  queuedEvents.push({ event, data });
  if (queuedEvents.length > 200) queuedEvents.shift();
}

function emitEvent(event, data) {
  if (event === 'mirror-status') {
    for (const preview of [mirrorWindow, broadcastWindow, floatWindow]) if (preview && !preview.isDestroyed()) preview.webContents.send('mapper:event', { event, data });
  }
  if (!mainWindow || mainWindow.isDestroyed() || mainWindow.webContents.isLoading()) {
    queueEvent(event, data);
    return;
  }
  mainWindow.webContents.send('mapper:event', { event, data });
}

function flushQueuedEvents() {
  if (!mainWindow || mainWindow.isDestroyed() || mainWindow.webContents.isLoading()) return;
  const pending = queuedEvents;
  queuedEvents = [];
  for (const message of pending) mainWindow.webContents.send('mapper:event', message);
}

function validProfile(value) {
  if (!value || typeof value !== 'object' || Array.isArray(value)) return false;
  try {
    const json = JSON.stringify(value);
    return typeof json === 'string' && Buffer.byteLength(json, 'utf8') <= 1024 * 1024;
  } catch {
    return false;
  }
}

function requireBackend() {
  if (!backend && !isClosing) startBackend();
  if (!backend) throw new BackendRpcError('Backend is not running. Check the backend error notification and application log.', 'BACKEND_UNAVAILABLE');
  return backend;
}

function registerIpcHandlers() {
  if (handlersRegistered) return;
  handlersRegistered = true;
  const handle = (channel, callback, allowPreview = false) => ipcMain.handle(channel, async (event, ...args) => {
    assertTrustedSender(event, allowPreview);
    if (isClosing && channel !== 'window:close') throw new BackendRpcError('Application is shutting down.', 'APP_CLOSING');
    return callback(...args);
  });

  handle('mapper:bootstrap', async () => {
    const profile = await loadOrCreateDefaultProfile();
    let referenceImage = null;
    const persistedImagePath = await findPersistedReferenceImage();
    const imagePath = persistedImagePath || findReferenceImage();
    if (imagePath) {
      try { referenceImage = await readImageData(imagePath); }
      catch (error) {
        emitEvent('backend-error', {
          message: `${persistedImagePath ? '已保存的参考图无法读取' : '默认参考图无法读取'}：${error.message}${persistedImagePath ? '；请重新导入参考图，当前会回退到内置图。' : ''}`,
          code: 'REFERENCE_IMAGE_ERROR',
        });
        if (persistedImagePath) {
          const bundledPath = findReferenceImage();
          if (bundledPath) {
            try { referenceImage = await readImageData(bundledPath); }
            catch (fallbackError) {
              emitEvent('backend-error', { message: `内置参考图也无法读取：${fallbackError.message}`, code: 'REFERENCE_IMAGE_FALLBACK_ERROR' });
            }
          }
        }
      }
    }
    flushQueuedEvents();
    return { profile, referenceImage, settings: { floatWindowOpen: !!floatWindow && !floatWindow.isDestroyed() }, version: APP_VERSION };
  });
  handle('mapper:detect', () => requireBackend().request('detect', {}, { timeoutMs: 15000 }));
  handle('mapper:controller-state', (controller) => {
    if (!Number.isInteger(controller) || controller < 0 || controller > 3) throw new TypeError('controller must be an integer from 0 to 3.');
    return requireBackend().request('controller_state', { controller }, { timeoutMs: 5000 });
  });
  handle('mapper:validate-profile', async (profile) => {
    assertProfile(profile);
    return requireBackend().request('validate_profile', { profile }, { timeoutMs: 3000 });
  });
  handle('mapper:start', async (input) => {
    if (isClosing) throw new BackendRpcError('Application is shutting down.', 'APP_CLOSING');
    assertStartInput(input);
    const profile = await validateProfileWithPython(input.profile);
    return requireBackend().request('start', { ...input, profile }, { timeoutMs: 3000 });
  });
  handle('mapper:stop', () => requireBackend().stop({ timeoutMs: 8000 }));
  handle('mapper:get-status', () => requireBackend().request('status', {}, { timeoutMs: 5000 }));
  handle('mapper:capture', async (udid) => {
    assertUdid(udid);
    const result = await requireBackend().request('capture', { udid }, { timeoutMs: 40000 });
    const image = validateImageResult(result, 'capture');
    await persistReferenceImage(image);
    return image;
  });
  handle('mapper:save-profile', async (profile) => {
    assertProfile(profile);
    const validated = await validateProfileWithPython(profile);
    const profilePath = await userProfilePath();
    await atomicWriteProfile(profilePath, validated);
    return { profile: validated, path: profilePath };
  });
  handle('mapper:load-profile', async () => {
    const result = await showOpenDialog({
      title: '加载配置文件',
      properties: ['openFile'],
      filters: [{ name: 'JSON profile', extensions: ['json'] }],
    });
    if (result.canceled || !result.filePaths.length) return null;
    const profileFile = result.filePaths[0];
    const profileStat = await fsp.stat(profileFile);
    if (profileStat.size > 1024 * 1024) throw new Error('Profile JSON exceeds the 1 MiB size limit.');
    const text = await fsp.readFile(profileFile, 'utf8');
    if (Buffer.byteLength(text, 'utf8') > 1024 * 1024) throw new Error('Profile JSON exceeds the 1 MiB size limit.');
    let profile;
    try { profile = JSON.parse(text); }
    catch (error) { throw new Error(`所选配置不是有效 JSON：${error.message}`); }
    assertProfile(profile);
    return validateProfileWithPython(profile);
  });
  handle('mapper:import-image', importImage);
  handle('mapper:export-logs', exportLogs);

  handle('mapper:mirror-start', options => {
    if (!options || typeof options !== 'object' || Array.isArray(options) || Object.keys(options).some(key => !['quality', 'name', 'source', 'udid'].includes(key))) throw new TypeError('Invalid mirror options.');
    if (!['balanced', 'sharp', 'native'].includes(options.quality)) throw new TypeError('Unknown mirror quality.');
    if (options.source !== undefined && !['usb', 'airplay'].includes(options.source)) throw new TypeError('Unknown mirror source.');
    if ((options.source ?? 'usb') === 'usb') assertUdid(options.udid);
    if (options.name !== undefined && (typeof options.name !== 'string' || options.name.length < 1 || options.name.length > 64 || /[\u0000-\u001f]/.test(options.name))) throw new TypeError('Invalid receiver name.');
    return mirror.start(options);
  });
  handle('mapper:mirror-stop', () => mirror.stop());
  handle('mapper:mirror-restart-airplay', () => mirror.restartAirPlay());
  handle('mapper:mirror-status', () => mirror.getStatus(), true);
  handle('mapper:mirror-select-device', id => { assertMirrorDeviceId(id); return mirror.selectDevice(id); });
  handle('mapper:mirror-frame', (sequence = 0, deviceId) => {
    assertMirrorSequence(sequence); if (deviceId !== undefined) assertMirrorDeviceId(deviceId);
    const frame = mirror.getFrame(sequence, deviceId);
    return frame;
  }, true);
  handle('mapper:mirror-audio', (sequence = 0, deviceId) => {
    assertMirrorSequence(sequence); if (deviceId !== undefined) assertMirrorDeviceId(deviceId);
    return mirror.getAudio(sequence, deviceId);
  }, true);
  handle('mapper:save-reference-image', async image => {
    const validated = validateImageResult(image, 'reference image');
    const dimensions = imageSize(Buffer.from(validated.dataUrl.split(',')[1], 'base64'));
    if (dimensions.width !== validated.width || dimensions.height !== validated.height) throw new Error('Image dimensions do not match the data.');
    await persistReferenceImage(validated);
    emitEvent('reference-image', validated);
    return validated;
  });
  handle('mapper:open-mirror-window', () => openMirrorWindow());
  handle('mapper:open-broadcast-window', () => openBroadcastWindow());
  handle('mapper:open-float-window', () => openFloatWindow());
  handle('mapper:stream-source-start', () => streamSource.start());
  handle('mapper:stream-source-stop', () => streamSource.stop());
  handle('mapper:stream-source-status', () => streamSource.getStatus());
  handle('mapper:copy-text', value => {
    if (typeof value !== 'string' || value.length > 4096) throw new TypeError('Invalid copy text.');
    clipboard.writeText(value); return true;
  });
  handle('mapper:reset-touches', () => requireBackend().request('reset_touches', {}, { timeoutMs: 3000 }));

  for (const channel of ['window:minimize', 'window:toggle-maximize', 'window:close', 'window:toggle-fullscreen', 'window:exit-fullscreen', 'window:get-fullscreen', 'window:toggle-always-on-top', 'window:get-always-on-top']) {
    ipcMain.handle(channel, (event) => {
      const window = assertTrustedSender(event, true);
      if (channel === 'window:minimize') return window.minimize();
      if (channel === 'window:toggle-fullscreen') { window.setFullScreen(!window.isFullScreen()); return window.isFullScreen(); }
      if (channel === 'window:exit-fullscreen') { window.setFullScreen(false); return false; }
      if (channel === 'window:get-fullscreen') return window.isFullScreen();
      if (channel === 'window:toggle-maximize') {
        if (window.isMaximized()) window.unmaximize(); else window.maximize();
        return window.isMaximized();
      }
      if (channel === 'window:toggle-always-on-top' || channel === 'window:get-always-on-top') {
        if (window !== floatWindow) throw new Error('Always-on-top is only available on the floating mirror window.');
        if (channel === 'window:get-always-on-top') return window.isAlwaysOnTop();
        window.setAlwaysOnTop(!window.isAlwaysOnTop(), 'screen-saver');
        return window.isAlwaysOnTop();
      }
      if (window === mirrorWindow || window === broadcastWindow || window === floatWindow) { window.close(); return; }
      return shutdownApp();
    });
  }

  if (mainWindow) mainWindow.webContents.on('did-finish-load', flushQueuedEvents);
}

function assertTrustedSender(event, allowPreview = false) {
  const owner = [mainWindow, ...(allowPreview ? [mirrorWindow, broadcastWindow, floatWindow] : [])].find(window => window && !window.isDestroyed() && event.sender === window.webContents);
  if (!owner) {
    throw new Error('Untrusted IPC sender.');
  }
  const frame = event.senderFrame;
  if (!frame || frame !== event.sender.mainFrame || !allowedRendererUrl(frame.url)) {
    throw new Error('IPC sender frame is not the application renderer.');
  }
  return owner;
}

function assertMirrorSequence(value) {
  if (!Number.isSafeInteger(value) || value < 0) throw new TypeError('Invalid frame sequence.');
}

function assertMirrorDeviceId(value) {
  if (typeof value !== 'string' || value.length < 1 || value.length > 256 || /[\u0000-\u001f]/.test(value)) throw new TypeError('Invalid mirror device id.');
}

function assertProfile(profile) {
  if (!validProfile(profile)) throw new TypeError('profile must be a JSON object smaller than 1 MiB.');
}

async function validateProfileWithPython(profile) {
  const result = await requireBackend().request('validate_profile', { profile }, { timeoutMs: 3000 });
  if (result === false || (result && typeof result === 'object' && result.valid === false)) {
    const error = new Error(result && typeof result.message === 'string' ? result.message : 'Python rejected the profile schema.');
    error.code = result && typeof result.code === 'string' ? result.code : 'PROFILE_INVALID';
    throw error;
  }
  if (result && typeof result === 'object' && validProfile(result.profile)) return result.profile;
  if (result && typeof result === 'object' && Object.hasOwn(result, 'name') && Object.hasOwn(result, 'left_stick') && validProfile(result)) return result;
  return profile;
}

function isProfileValidationError(error) {
  return ['PROFILE_INVALID', 'INVALID_PROFILE', 'invalid_profile', 'VALIDATION_ERROR', 'ValueError'].includes(error && error.code);
}

function assertUdid(udid) {
  if (typeof udid !== 'string' || udid.length < 1 || udid.length > 256 || /[\u0000-\u001f\u007f]/.test(udid)) {
    throw new TypeError('udid must be a non-empty string of at most 256 characters.');
  }
}

function assertStartInput(input) {
  if (!input || typeof input !== 'object' || Array.isArray(input)) throw new TypeError('start expects an object.');
  const keys = Object.keys(input).filter(key => key !== 'stick_settle_ms').sort().join(',');
  if (keys !== 'calibrated,controller,mode,profile,udid') throw new TypeError('start requires profile, controller, mode, udid, and calibrated.');
  if (input.stick_settle_ms !== undefined && (!Number.isFinite(input.stick_settle_ms) || input.stick_settle_ms < 0 || input.stick_settle_ms > 100)) throw new TypeError('stick_settle_ms must be between 0 and 100.');
  assertProfile(input.profile);
  if (!Number.isInteger(input.controller) || input.controller < 0 || input.controller > 3) throw new TypeError('controller must be an integer from 0 to 3.');
  if (input.mode !== 'simulate' && input.mode !== 'live') throw new TypeError("mode must be 'simulate' or 'live'.");
  if (typeof input.calibrated !== 'boolean') throw new TypeError('calibrated must be a boolean.');
  if (input.mode === 'live') {
    assertUdid(input.udid);
    if (input.calibrated !== true) throw new TypeError('Live mode requires explicit calibration confirmation.');
  } else if (input.udid !== null && input.udid !== '') {
    assertUdid(input.udid);
  }
}

function userProfilePath() {
  return path.join(app.getPath('userData'), 'profiles', 'default.json');
}

function bundledProfilePath() {
  const root = app.isPackaged ? process.resourcesPath : appRoot();
  return path.join(root, 'profiles', 'nba2k-allstar-mini6-controller-layout.json');
}

async function loadOrCreateDefaultProfile() {
  const destination = await userProfilePath();
  const bundled = bundledProfilePath();
  await fsp.mkdir(path.dirname(destination), { recursive: true });
  try {
    const stat = await fsp.stat(destination);
    if (stat.size > 1024 * 1024) throw new TypeError('Persisted profile exceeds the 1 MiB size limit.');
    const raw = await fsp.readFile(destination, 'utf8');
    const profile = JSON.parse(raw);
    assertProfile(profile);
    const validated = await validateProfileWithPython(profile);
    const migration = migrateRightStickPress(validated);
    if (migration.changed) {
      await fsp.copyFile(destination, `${destination}.before-r3`, fs.constants.COPYFILE_EXCL).catch(error => { if (error.code !== 'EEXIST') throw error; });
      const migrated = await validateProfileWithPython(migration.profile);
      await atomicWriteProfile(destination, migrated);
      emitEvent('toast', { message: '已为右摇杆按下添加 RS 长按，原有坐标与范围已保留。' });
      return migrated;
    }
    return validated;
  } catch (error) {
    if (error && error.code === 'ENOENT') {
      const profile = JSON.parse(await fsp.readFile(bundled, 'utf8'));
      assertProfile(profile);
      const validated = await validateProfileWithPython(profile);
      await atomicWriteProfile(destination, validated);
      return validated;
    }
    if (!(error instanceof SyntaxError) && !(error instanceof TypeError) && !isProfileValidationError(error)) throw error;

    const backupPath = `${destination}.invalid-${new Date().toISOString().replace(/[:.]/g, '-')}`;
    try {
      await fsp.copyFile(destination, backupPath, fs.constants.COPYFILE_EXCL);
    } catch (backupError) {
      throw new Error(`保存的配置无效，且无法建立备份（${backupError.message}）。原文件仍保留在 ${destination}。原错误：${error.message}`);
    }
    emitEvent('error', {
      message: `已将无效配置备份到 ${backupPath}，并恢复随应用提供的默认配置。请检查备份内容。`,
      backupPath,
      error: error.message,
    });
    const profile = JSON.parse(await fsp.readFile(bundled, 'utf8'));
    assertProfile(profile);
    const validated = await validateProfileWithPython(profile);
    await atomicWriteProfile(destination, validated);
    return validated;
  }
}

async function atomicWriteProfile(destination, profile) {
  await fsp.mkdir(path.dirname(destination), { recursive: true });
  const temporary = `${destination}.tmp-${process.pid}-${Date.now()}`;
  const content = `${JSON.stringify(profile, null, 2)}\n`;
  let handle;
  try {
    handle = await fsp.open(temporary, 'wx', 0o600);
    await handle.writeFile(content, 'utf8');
    await handle.sync();
    await handle.close();
    handle = null;
    await fsp.rename(temporary, destination);
  } catch (error) {
    if (handle) await handle.close().catch(() => {});
    await fsp.rm(temporary, { force: true }).catch(() => {});
    throw error;
  }
}

function findReferenceImage() {
  const roots = app.isPackaged
    ? [path.join(appRoot(), 'dist', 'assets')]
    : [path.resolve(__dirname, '..', 'public', 'assets'), path.join(appRoot(), 'dist', 'assets')];
  for (const extension of ['png', 'jpg', 'jpeg', 'webp']) {
    for (const directory of roots) {
      const candidate = path.join(directory, `controller-reference.${extension}`);
      if (fs.existsSync(candidate)) return candidate;
    }
  }
  return null;
}

async function readImageData(imagePath) {
  const stat = await fsp.stat(imagePath);
  if (stat.size <= 0 || stat.size > MAX_IMAGE_BYTES) throw new Error('Image must be between 1 byte and 20 MiB.');
  const buffer = await fsp.readFile(imagePath);
  const mime = imageMime(buffer);
  if (!mime) throw new Error('Image contents must be PNG, JPEG, or WebP.');
  const extension = path.extname(imagePath).toLowerCase();
  if ((extension === '.png' && mime !== 'image/png') ||
      (['.jpg', '.jpeg'].includes(extension) && mime !== 'image/jpeg') ||
      (extension === '.webp' && mime !== 'image/webp')) {
    throw new Error('Image extension does not match its contents.');
  }
  const size = imageSize(buffer);
  if (!validImageDimensions(size.width, size.height)) throw new Error('Image dimensions are invalid or too large.');
  return { dataUrl: `data:${mime};base64,${buffer.toString('base64')}`, width: size.width, height: size.height };
}

function imageMime(buffer) {
  if (buffer.length >= 8 && buffer.subarray(0, 8).equals(Buffer.from([137, 80, 78, 71, 13, 10, 26, 10]))) return 'image/png';
  if (buffer.length >= 3 && buffer[0] === 0xff && buffer[1] === 0xd8 && buffer[2] === 0xff) return 'image/jpeg';
  if (buffer.length >= 12 && buffer.toString('ascii', 0, 4) === 'RIFF' && buffer.toString('ascii', 8, 12) === 'WEBP') return 'image/webp';
  return null;
}

function validImageDimensions(width, height) {
  return Number.isInteger(width) && Number.isInteger(height) && width > 0 && height > 0 &&
    width <= 16384 && height <= 16384 && width * height <= 40_000_000;
}

async function importImage() {
  const result = await showOpenDialog({
    title: '导入控制器参考图',
    properties: ['openFile'],
    filters: [{ name: 'Images', extensions: ['png', 'jpg', 'jpeg', 'webp'] }],
  });
  if (result.canceled || !result.filePaths.length) return null;
  const imagePath = result.filePaths[0];
  const extension = path.extname(imagePath).toLowerCase();
  if (!['.png', '.jpg', '.jpeg', '.webp'].includes(extension)) throw new Error('仅支持 PNG、JPG 和 WebP 图片。');
  const image = await readImageData(imagePath);
  await persistReferenceImage(image);
  return image;
}

async function findPersistedReferenceImage() {
  const directory = path.join(app.getPath('userData'), 'reference');
  let entries;
  try { entries = await fsp.readdir(directory, { withFileTypes: true }); }
  catch (error) {
    if (error.code === 'ENOENT') return null;
    emitEvent('backend-error', { message: `无法读取已保存的参考图目录：${error.message}`, code: 'REFERENCE_IMAGE_READ_ERROR' });
    return null;
  }
  const candidates = entries
    .filter((entry) => entry.isFile() && /^reference\.(?:png|jpe?g|webp)$/i.test(entry.name))
    .map((entry) => path.join(directory, entry.name));
  if (!candidates.length) return null;
  const dated = (await Promise.all(candidates.map(async (candidate) => {
    try {
      return { candidate, mtimeMs: (await fsp.stat(candidate)).mtimeMs };
    } catch (error) {
      emitEvent('backend-error', {
        message: `已保存的参考图无法检查：${path.basename(candidate)}（${error.message}）；将尝试其他参考图或回退到内置图。`,
        code: 'REFERENCE_IMAGE_READ_ERROR',
      });
      return null;
    }
  }))).filter(Boolean);
  if (!dated.length) return null;
  dated.sort((left, right) => right.mtimeMs - left.mtimeMs);
  return dated[0].candidate;
}

async function persistReferenceImage(image) {
  const validated = validateImageResult(image, 'reference image');
  const match = /^data:image\/(png|jpeg|webp);base64,([A-Za-z0-9+/]*={0,2})$/.exec(validated.dataUrl);
  if (!match) throw new Error('Reference image has an unsupported data URL.');
  const buffer = Buffer.from(match[2], 'base64');
  const mime = imageMime(buffer);
  const expectedMime = `image/${match[1]}`;
  if (mime !== expectedMime) throw new Error('Reference image data does not match its MIME type.');

  const extension = match[1] === 'jpeg' ? 'jpg' : match[1];
  const directory = path.join(app.getPath('userData'), 'reference');
  const destination = path.join(directory, `reference.${extension}`);
  const temporary = `${destination}.tmp-${process.pid}-${randomUUID()}`;
  await fsp.mkdir(directory, { recursive: true });
  let handle;
  try {
    handle = await fsp.open(temporary, 'wx', 0o600);
    await handle.writeFile(buffer);
    await handle.sync();
    await handle.close();
    handle = null;
    await fsp.rename(temporary, destination);
  } catch (error) {
    if (handle) await handle.close().catch(() => {});
    await fsp.rm(temporary, { force: true }).catch(() => {});
    throw new Error(`无法原子保存参考图：${error.message}`);
  }

  const olderFiles = await fsp.readdir(directory, { withFileTypes: true }).catch(() => []);
  await Promise.all(olderFiles
    .filter((entry) => entry.isFile() && /^reference\.(?:png|jpe?g|webp)$/i.test(entry.name) && entry.name !== path.basename(destination))
    .map((entry) => fsp.rm(path.join(directory, entry.name), { force: true }).catch(() => {})));
  return destination;
}

function validateImageResult(value, source) {
  if (!value || typeof value !== 'object' || typeof value.dataUrl !== 'string' || !validImageDimensions(value.width, value.height)) {
    throw new Error(`${source} did not return a valid image payload.`);
  }
  const match = /^data:image\/(?:png|jpeg|webp);base64,([A-Za-z0-9+/]*={0,2})$/.exec(value.dataUrl);
  if (!match || value.dataUrl.length > Math.ceil(MAX_IMAGE_BYTES * 4 / 3) + 64 || Buffer.from(match[1], 'base64').length > MAX_IMAGE_BYTES) {
    throw new Error(`${source} returned an unsupported or oversized image.`);
  }
  return { dataUrl: value.dataUrl, width: value.width, height: value.height };
}

async function exportLogs(text) {
  if (typeof text !== 'string' || Buffer.byteLength(text, 'utf8') > MAX_EXPORT_BYTES) {
    throw new TypeError('text must be a string no larger than 4 MiB.');
  }
  const result = await showSaveDialog({
    title: '导出运行日志',
    defaultPath: path.join(app.getPath('documents'), 'controller-mapping.log'),
    filters: [{ name: 'Log file', extensions: ['log', 'txt'] }],
  });
  if (result.canceled || !result.filePath) return null;
  await fsp.writeFile(result.filePath, text, { encoding: 'utf8', flag: 'w', mode: 0o600 });
  return { path: result.filePath };
}

async function showOpenDialog(options) {
  const stub = consumeSmokeDialog('open');
  if (stub) return stub;
  return dialog.showOpenDialog(mainWindow, options);
}

async function showSaveDialog(options) {
  const stub = consumeSmokeDialog('save');
  if (stub) return stub;
  return dialog.showSaveDialog(mainWindow, options);
}

function consumeSmokeDialog(kind) {
  if (process.env.MAPPER_SMOKE_TEST !== '1' || !smokeDialogStub || !mainWindow || mainWindow.isDestroyed()) return null;
  if (smokeDialogStub.windowId !== mainWindow.id || smokeDialogStub.webContentsId !== mainWindow.webContents.id) {
    smokeDialogStub = null;
    return null;
  }
  if (kind === 'open') {
    const filePath = smokeDialogStub.openPaths.shift();
    return filePath ? { canceled: false, filePaths: [filePath] } : null;
  }
  const filePath = smokeDialogStub.savePath;
  smokeDialogStub.savePath = '';
  return filePath ? { canceled: false, filePath } : null;
}

function appendTail(current, chunk, maxBytes) {
  const joined = Buffer.concat([Buffer.from(current, 'utf8'), Buffer.isBuffer(chunk) ? chunk : Buffer.from(String(chunk))]);
  return joined.subarray(Math.max(0, joined.length - maxBytes)).toString('utf8');
}

function appendLog(text) {
  logWrite = logWrite.then(async () => {
    const directory = path.join(app.getPath('userData'), 'logs');
    const logPath = path.join(directory, 'backend.log');
    await fsp.mkdir(directory, { recursive: true });
    let existing = '';
    try {
      const handle = await fsp.open(logPath, 'r');
      const stat = await handle.stat();
      const size = Math.min(stat.size, MAX_LOG_BYTES);
      const buffer = Buffer.alloc(size);
      await handle.read(buffer, 0, size, Math.max(0, stat.size - size));
      await handle.close();
      existing = buffer.toString('utf8');
    } catch (error) {
      if (error.code !== 'ENOENT') throw error;
    }
    const combined = Buffer.from(existing + text, 'utf8');
    const retained = combined.length > MAX_LOG_BYTES ? combined.subarray(combined.length - MAX_LOG_BYTES) : combined;
    await fsp.writeFile(logPath, retained);
  }).catch(() => {});
  return logWrite;
}

function shutdownApp() {
  if (closePromise) return closePromise;
  isClosing = true;
  closePromise = (async () => {
    if (streamSource) { try { await streamSource.stop(); } catch (error) { await appendLog(`stream shutdown: ${error.message}\n`); } }
    if (mirrorWindow && !mirrorWindow.isDestroyed()) mirrorWindow.close();
    if (broadcastWindow && !broadcastWindow.isDestroyed()) broadcastWindow.close();
    if (floatWindow && !floatWindow.isDestroyed()) floatWindow.close();
    // Release mapping while video still holds its USB lease, then let stopAll
    // finish the shared media teardown before the process exit deadline.
    if (backend && !backend.closed && !backend.dead) {
      try {
        let mapping = await backend.stop({ timeoutMs: 8000 });
        const restoreDeadline = Date.now() + 45_000;
        while (mapping?.running && Date.now() < restoreDeadline) {
          await new Promise(resolve => setTimeout(resolve, 250));
          mapping = await backend.request('status', {}, { timeoutMs: 3000 });
        }
        if (mapping?.running) throw new Error('映射和 USB 连接仍在释放，请稍后再试。');
      }
      catch (error) {
        await appendLog(`USB pre-close mapping stop: ${error.message}\n`);
        isClosing = false;
        closePromise = null;
        emitEvent('toast', { message: `暂未退出：${error.message}`, error: true });
        return false;
      }
    }
    if (mirror) {
      try { await mirror.stopAll(); }
      catch (error) {
        await appendLog(`mirror shutdown: ${error.message}\n`);
        if (backend && !backend.closed && !backend.dead) {
          const cleanup = await backend.request('usb_mirror_status', {}, { timeoutMs: 3000 }).catch(() => null);
          if (!cleanup || cleanup.cleanupPending !== false) {
            isClosing = false;
            closePromise = null;
            emitEvent('toast', { message: '投屏连接尚未完成清理，请稍后再试退出。', error: true });
            return false;
          }
          await appendLog(`USB cleanup finished with errors: ${cleanup.error || error.message}\n`);
        }
      }
    }
    globalShortcut.unregisterAll();
    const client = backend;
    if (client) {
      if (!backendShutdownPromise) {
        backendShutdownPromise = client.shutdown({ deadlineMs: 16000, stopTimeoutMs: 8000 });
      }
      try { await backendShutdownPromise; }
      catch (error) {
        await appendLog(`shutdown error: ${error.stack || error.message}\n`);
        if (typeof client.child.kill === 'function') {
          try { client.child.kill(); } catch { /* The child may already have exited. */ }
        }
      }
    }
    backend = null;
    await logWrite;
    readyToCloseWindow = true;
    if (mainWindow && !mainWindow.isDestroyed()) mainWindow.close();
    allowWindowClose = true;
    app.quit();
    return true;
  })();
  return closePromise;
}

module.exports = {
  APP_NAME,
  APP_VERSION,
  assertStartInput,
  validateImageResult,
};
