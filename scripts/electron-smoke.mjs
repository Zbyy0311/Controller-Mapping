import { execFileSync } from 'node:child_process';
import { createHash, randomUUID } from 'node:crypto';
import { createRequire } from 'node:module';
import { setTimeout as delay } from 'node:timers/promises';
import path from 'node:path';
import os from 'node:os';
import fs from 'node:fs/promises';
import { fileURLToPath } from 'node:url';
import { _electron } from 'playwright';
import { isDeepStrictEqual } from 'node:util';

const require = createRequire(import.meta.url);
const root = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..');
const electronBinary = require('electron');
const mainEntry = path.join(root, 'electron', 'main.cjs');
const appVersion = require('../package.json').version;
const bundledProfilePath = path.join(root, 'profiles', 'nba2k-allstar-mini6-controller-layout.json');
const bundledReferencePaths = ['png', 'jpg', 'jpeg', 'webp'].map((extension) => path.join(root, 'public', 'assets', `controller-reference.${extension}`));

async function findBundledReferencePath() {
  for (const candidate of bundledReferencePaths) {
    if (await fs.stat(candidate).then((stat) => stat.isFile()).catch(() => false)) return candidate;
  }
  return null;
}

function parseArguments(argv) {
  const parsed = { packaged: null, outputDir: null };
  for (let index = 0; index < argv.length; index += 1) {
    const argument = argv[index];
    if (argument === '--packaged') {
      const next = argv[index + 1];
      if (next && !next.startsWith('--')) {
        parsed.packaged = path.resolve(next);
        index += 1;
      } else {
        parsed.packaged = true;
      }
    } else if (argument.startsWith('--packaged=')) {
      parsed.packaged = path.resolve(argument.slice('--packaged='.length));
    } else if (argument === '--output-dir') {
      const next = argv[index + 1];
      if (!next || next.startsWith('--')) throw new Error('--output-dir requires a path.');
      parsed.outputDir = path.resolve(next);
      index += 1;
    } else if (argument.startsWith('--output-dir=')) {
      parsed.outputDir = path.resolve(argument.slice('--output-dir='.length));
    } else {
      throw new Error(`Unknown option: ${argument}`);
    }
  }
  return parsed;
}

function check(condition, message, details) {
  if (!condition) {
    const error = new Error(message);
    if (details !== undefined) error.details = details;
    throw error;
  }
}

function samePath(left, right) {
  const first = path.resolve(left);
  const second = path.resolve(right);
  return process.platform === 'win32' ? first.toLowerCase() === second.toLowerCase() : first === second;
}

async function withTimeout(promise, timeoutMs, label) {
  let timer;
  try {
    return await Promise.race([
      promise,
      new Promise((_, reject) => {
        timer = setTimeout(() => reject(new Error(`${label} exceeded ${timeoutMs} ms.`)), timeoutMs);
      }),
    ]);
  } finally {
    clearTimeout(timer);
  }
}

async function chooseOutputDirectory(configured) {
  if (configured) {
    await fs.mkdir(configured, { recursive: true });
    return configured;
  }
  return fs.mkdtemp(path.join(os.tmpdir(), 'controller-mapping-electron-smoke-'));
}

function crc32(buffer) {
  let crc = 0xffffffff;
  for (const byte of buffer) {
    crc ^= byte;
    for (let bit = 0; bit < 8; bit += 1) crc = (crc >>> 1) ^ (0xedb88320 & -(crc & 1));
  }
  return (crc ^ 0xffffffff) >>> 0;
}

function pngChunk(type, data) {
  const name = Buffer.from(type, 'ascii');
  const body = Buffer.concat([name, data]);
  const header = Buffer.alloc(4);
  header.writeUInt32BE(data.length);
  const checksum = Buffer.alloc(4);
  checksum.writeUInt32BE(crc32(body));
  return Buffer.concat([header, body, checksum]);
}

function makeTestPng(width = 320, height = 180) {
  const header = Buffer.alloc(13);
  header.writeUInt32BE(width, 0);
  header.writeUInt32BE(height, 4);
  header[8] = 8;
  header[9] = 6;
  const rows = Buffer.alloc(height * (1 + width * 4));
  for (let y = 0; y < height; y += 1) {
    const rowOffset = y * (1 + width * 4);
    rows[rowOffset] = 0;
    for (let x = 0; x < width; x += 1) {
      const offset = rowOffset + 1 + x * 4;
      rows[offset] = x < width / 2 ? 30 : 30;
      rows[offset + 1] = x < width / 2 ? 150 : 90;
      rows[offset + 2] = x < width / 2 ? 220 : 80;
      rows[offset + 3] = 255;
    }
  }
  return Buffer.concat([
    Buffer.from([137, 80, 78, 71, 13, 10, 26, 10]),
    pngChunk('IHDR', header),
    pngChunk('IDAT', awaitableDeflate(rows)),
    pngChunk('IEND', Buffer.alloc(0)),
  ]);
}

function awaitableDeflate(rows) {
  return require('node:zlib').deflateSync(rows);
}

async function readBackendExited(receiptPath, expectedPid, report) {
  const deadline = Date.now() + 5000;
  while (Date.now() < deadline) {
    try {
      const lines = (await fs.readFile(receiptPath, 'utf8')).trim().split(/\r?\n/).filter(Boolean);
      const matching = lines.map((line) => JSON.parse(line)).find((item) => item.pid === expectedPid && item.exited);
      if (matching) {
        report.backendExitReceipt = matching;
        return matching;
      }
    } catch {
      // The main process writes the child close receipt immediately before app quit.
    }
    await delay(100);
  }
  return null;
}

function parseCsvRow(line) {
  const columns = [];
  let value = '';
  let quoted = false;
  for (let index = 0; index < line.length; index += 1) {
    const character = line[index];
    if (character === '"' && quoted && line[index + 1] === '"') {
      value += '"';
      index += 1;
    } else if (character === '"') {
      quoted = !quoted;
    } else if (character === ',' && !quoted) {
      columns.push(value);
      value = '';
    } else {
      value += character;
    }
  }
  columns.push(value);
  return columns;
}

async function verifyPidExited(pid) {
  if (process.platform !== 'win32' || !Number.isInteger(pid) || pid <= 0) return { checked: false, alive: null };
  try {
    const output = execFileSync('tasklist', ['/FI', `PID eq ${pid}`, '/FO', 'CSV', '/NH'], { encoding: 'utf8', windowsHide: true });
    const alive = output.split(/\r?\n/).map(parseCsvRow).some((columns) => columns[1] === String(pid));
    return { checked: true, alive, output: output.trim() };
  } catch (error) {
    return { checked: false, alive: null, error: error.message };
  }
}

function waitForProcessExit(child, timeoutMs) {
  if (child.exitCode !== null || child.signalCode !== null) return Promise.resolve(true);
  return new Promise((resolve) => {
    let timer;
    const finish = (exited) => {
      clearTimeout(timer);
      child.removeListener('exit', onExit);
      resolve(exited);
    };
    const onExit = () => finish(true);
    child.once('exit', onExit);
    timer = setTimeout(() => finish(child.exitCode !== null || child.signalCode !== null), timeoutMs);
  });
}

async function forceCloseApplication(application) {
  if (!application) return { exited: true, forced: false };
  const electronProcess = application.process();
  if (electronProcess.exitCode !== null || electronProcess.signalCode !== null) return { exited: true, forced: false };

  await application.evaluate(({ app }) => app.quit()).catch(() => {});
  if (await waitForProcessExit(electronProcess, 7000)) return { exited: true, forced: false };

  await application.close().catch(() => {});
  if (await waitForProcessExit(electronProcess, 2000)) return { exited: true, forced: true };

  try { electronProcess.kill(); } catch { /* The process may have exited concurrently. */ }
  return { exited: await waitForProcessExit(electronProcess, 3000), forced: true };
}

async function closeApplication(application, page, report) {
  if (!application) return;
  const electronProcess = application.process();
  if (electronProcess.exitCode === null && electronProcess.signalCode === null) {
    const snapshot = await application.evaluate(() => globalThis.__controllerMappingSmoke?.getBackendSnapshot?.() ?? null).catch(() => null);
    if (snapshot) report.backendBeforeClose = snapshot;

    if (page && !page.isClosed()) {
      await page.getByRole('button', { name: '关闭窗口', exact: true }).click().catch(() => {});
    } else {
      await application.evaluate(({ app }) => app.quit()).catch(() => {});
    }

    if (!await waitForProcessExit(electronProcess, 15000)) {
      report.gracefulCloseTimedOut = true;
      const forcedClose = await forceCloseApplication(application);
      report.electronForcedClose = forcedClose;
      check(forcedClose.exited, 'Electron process did not exit after graceful and forced close attempts.');
      throw new Error('The titlebar close button did not close the application gracefully.');
    }
    if (report.windowControls) report.windowControls.close = true;
  }

  const processSnapshot = report.backendBeforeClose ?? await application.evaluate(
    () => globalThis.__controllerMappingSmoke?.getBackendSnapshot?.() ?? null,
  ).catch(() => null);
  if (processSnapshot && !report.backendBeforeClose) report.backendBeforeClose = processSnapshot;
  if (processSnapshot?.pid) {
    const receiptPath = path.join(report.userDataDir, 'logs', 'backend-process-smoke.jsonl');
    const receipt = await readBackendExited(receiptPath, processSnapshot.pid, report);
    check(receipt, 'The spawned backend process did not report an exit after app close.', { pid: processSnapshot.pid });
    const tasklist = await verifyPidExited(processSnapshot.pid);
    report.tasklist = tasklist;
    if (tasklist.checked) check(!tasklist.alive, 'tasklist still reports the backend process alive after app close.', tasklist);
  } else {
    report.backendExit = 'not spawned (backend unavailable)';
  }
}

async function launchApplication({ mode, executablePath, devUrl, userDataDir, report }, onLaunched) {
  const environment = {
    ...process.env,
    MAPPER_USER_DATA_DIR: userDataDir,
    MAPPER_SMOKE_TEST: '1',
  };
  if (mode === 'dev' && devUrl) environment.VITE_DEV_SERVER_URL = devUrl;
  else delete environment.VITE_DEV_SERVER_URL;

  const application = await _electron.launch({
    executablePath,
    args: mode === 'dev' ? [mainEntry] : [],
    cwd: root,
    env: environment,
    timeout: 30000,
  });
  onLaunched?.(application);
  const page = await application.firstWindow({ timeout: 20000 });
  page.setDefaultTimeout(10000);
  page.on('pageerror', (error) => report.pageErrors.push(error.message));
  page.on('console', (message) => {
    if (message.type() === 'error') report.consoleErrors.push(message.text());
  });
  await page.locator('.input-monitor').waitFor({ state: 'visible', timeout: 20000 });
  await page.locator('.mapping-surface').waitFor({ state: 'visible' });
  return { application, page };
}

async function waitForWindowState(application, windowId, expected) {
  let actual = null;
  const deadline = Date.now() + 5000;
  do {
    actual = await application.evaluate(({ BrowserWindow }, id) => {
      const window = BrowserWindow.fromId(id);
      return window && !window.isDestroyed()
        ? { minimized: window.isMinimized(), maximized: window.isMaximized() }
        : null;
    }, windowId);
    if (actual && Object.entries(expected).every(([key, value]) => actual[key] === value)) return actual;
    await delay(100);
  } while (Date.now() < deadline);
  check(false, 'Titlebar button did not change the native window state.', { windowId, expected, actual });
}

async function verifyWindowButtons(application, page, windowId, preview = false) {
  const maximize = page.getByRole('button', { name: preview ? '最大化预览' : '最大化', exact: true });
  await maximize.click();
  await waitForWindowState(application, windowId, { maximized: true });
  await maximize.click();
  await waitForWindowState(application, windowId, { maximized: false });
  await page.getByRole('button', { name: preview ? '最小化预览' : '最小化', exact: true }).click();
  await waitForWindowState(application, windowId, { minimized: true });
  await application.evaluate(({ BrowserWindow }, id) => {
    const window = BrowserWindow.fromId(id);
    window.restore();
    window.focus();
  }, windowId);
  await waitForWindowState(application, windowId, { minimized: false });
  return { maximize: true, unmaximize: true, minimize: true, restored: true };
}

async function runInstance({ mode, executablePath, devUrl, report, userDataDir, fixturesDir, isRestart }) {
  await fs.mkdir(userDataDir, { recursive: true });
  await fs.mkdir(fixturesDir, { recursive: true });
  if (!isRestart) {
    const existingUserData = await fs.readdir(userDataDir);
    check(existingUserData.length === 0, 'Smoke userData directory must start empty.', existingUserData);
  }
  report.userDataDir = userDataDir;
  report.launch = { mode, executablePath, isRestart };
  let application = null;
  let page = null;
  try {
    const opened = await launchApplication(
      { mode, executablePath, devUrl, userDataDir, report },
      (launchedApplication) => { application = launchedApplication; },
    );
    page = opened.page;
    const identity = await application.evaluate(() => globalThis.__controllerMappingSmoke?.getWindowIdentity?.() ?? null);
    check(identity && Number.isInteger(identity.windowId) && Number.isInteger(identity.webContentsId), 'Smoke dialog bridge is unavailable.');
    const processPaths = await application.evaluate(({ app }) => ({
      lockAcquired: globalThis.__controllerMappingSmoke?.hasSingleInstanceLock?.() ?? false,
      actualUserDataPath: globalThis.__controllerMappingSmoke?.getUserDataPath?.() ?? null,
      defaultUserDataPath: globalThis.__controllerMappingSmoke?.getDefaultUserDataPath?.() ?? null,
      appDataPath: app.getPath('appData'),
      appName: app.getName(),
    }));
    check(processPaths.lockAcquired, 'Electron did not acquire the isolated single-instance lock.', processPaths);
    check(samePath(processPaths.actualUserDataPath, userDataDir), 'Electron did not use the requested isolated userData directory.', processPaths);
    report.instanceIsolation = processPaths;

    const apiKeys = await page.evaluate(() => Object.keys(window.mapper ?? {}).sort());
    const expectedApiKeys = [
      'bootstrap', 'capture', 'close', 'controllerState', 'detect', 'exportLogs', 'getStatus',
      'importImage', 'loadProfile', 'minimize', 'onEvent', 'saveProfile', 'start', 'stop',
      'toggleMaximize', 'validateProfile', 'mirrorStart', 'mirrorStop', 'mirrorStatus',
      'mirrorSelectDevice', 'mirrorFrame', 'mirrorAudio', 'saveReferenceImage', 'openMirrorWindow',
      'mirrorRestartAirPlay', 'openBroadcastWindow', 'openFloatWindow', 'toggleAlwaysOnTop',
      'getAlwaysOnTop', 'streamSourceStart', 'streamSourceStop',
      'streamSourceStatus', 'copyText', 'toggleFullscreen', 'exitFullscreen', 'getFullscreen', 'resetTouches',
    ].sort();
    check(JSON.stringify(apiKeys) === JSON.stringify(expectedApiKeys), 'The renderer mapper API contract differs.', { apiKeys });
    const rendererSecurity = await page.evaluate(() => ({
      mapperAvailable: !!window.mapper,
      nodeRequire: typeof window.require,
      process: typeof window.process,
    }));
    check(rendererSecurity.mapperAvailable && rendererSecurity.nodeRequire === 'undefined' && rendererSecurity.process === 'undefined', 'Renderer isolation checks failed.', rendererSecurity);
    report.apiContract = apiKeys;
    report.rendererSecurity = rendererSecurity;

    check(await page.locator('.workspace-id, .game-tile').count() === 0, 'Removed workspace or game title card is still rendered.');
    check(await page.getByRole('button', { name: '参考图', exact: true }).count() === 0, 'Reference image tab is still rendered.');
    await page.getByRole('button', { name: '真实输出', exact: true }).click();
    check(await page.getByRole('checkbox', { name: '当前布局已校准' }).count() === 0, 'Calibration confirmation is still required.');
    await page.getByRole('button', { name: '模拟', exact: true }).click();
    report.simplifiedUi = { workspaceCardRemoved: true, gameCardRemoved: true, referenceTabRemoved: true, calibrationCheckboxRemoved: true };

    if (!isRestart) {
      report.windowControls = await verifyWindowButtons(application, page, identity.windowId);
      const previewOpened = application.waitForEvent('window');
      await page.evaluate(() => window.mapper.openMirrorWindow());
      const preview = await previewOpened;
      await preview.locator('.mirror-preview-toolbar').waitFor({ state: 'visible' });
      const previewHandle = await application.browserWindow(preview);
      const previewId = await previewHandle.evaluate(window => window.id);
      report.previewWindowControls = await verifyWindowButtons(application, preview, previewId, true);
      const previewClosed = preview.waitForEvent('close');
      await preview.getByRole('button', { name: '关闭预览', exact: true }).click();
      await previewClosed;
      check(!page.isClosed() && application.process().exitCode === null, 'Closing the preview also closed the main window.');
      report.previewWindowControls.close = true;
      report.previewWindowControls.mainWindowPreserved = true;
    }

    const bootstrap = await page.evaluate(() => window.mapper.bootstrap());
    check(bootstrap.version === appVersion, 'Unexpected application version.', bootstrap.version);
    check(bootstrap.profile?.name && bootstrap.profile?.left_stick, 'Bootstrap did not return the default profile.');
    check(bootstrap.referenceImage?.dataUrl?.startsWith('data:image/'), 'Bootstrap did not return a bundled or persisted reference image.');
    check(Number.isInteger(bootstrap.referenceImage.width) && Number.isInteger(bootstrap.referenceImage.height), 'Bootstrap reference image dimensions are missing.');
    check(bootstrap.settings && typeof bootstrap.settings === 'object', 'Bootstrap settings must be an object.');
    check(await page.locator('.mapping-surface img').count() === 0, 'A static image is still rendered in the live-only canvas.');
    await page.locator('.canvas-empty').waitFor({ state: 'visible' });
    check(await page.locator('.map-marker').count() === 0, 'Mapping markers are shown without a live frame.');
    const displayedImage = null;
    await page.getByRole('button', { name: '连接 iPad', exact: true }).click();
    await page.locator('.mirror-panel').waitFor({ state: 'visible' });
    await page.getByRole('button', { name: '键位映射', exact: true }).click();
    await page.locator('.canvas-empty').waitFor({ state: 'visible' });
    report.liveOnlyCanvas = { staticImageAbsent: true, emptyStateVisible: true, markersHiddenWithoutFrame: true, connectionGuidance: true };
    const bundledProfile = JSON.parse(await fs.readFile(bundledProfilePath, 'utf8'));
    if (!isRestart) {
      check(bootstrap.profile.name === bundledProfile.name, 'Fresh userData did not bootstrap the bundled default profile.', {
        actual: bootstrap.profile.name,
        expected: bundledProfile.name,
      });
      check(isDeepStrictEqual(bootstrap.profile.buttons, bundledProfile.buttons),
        'Fresh userData did not bootstrap the bundled default button mappings.');
      const bundledReferencePath = await findBundledReferencePath();
      check(bundledReferencePath, 'No bundled controller reference image was found in public/assets.');
      const bundledReferenceBytes = await fs.readFile(bundledReferencePath);
      const bootstrapReferenceBytes = Buffer.from(bootstrap.referenceImage.dataUrl.split(',')[1], 'base64');
      check(bootstrapReferenceBytes.equals(bundledReferenceBytes), 'Fresh userData did not bootstrap the bundled reference image.');
      report.bundledReferenceFile = path.basename(bundledReferencePath);
    }
    report.bootstrap = {
      profileName: bootstrap.profile.name,
      version: bootstrap.version,
      referenceImage: { width: bootstrap.referenceImage.width, height: bootstrap.referenceImage.height },
      referenceSource: isRestart ? 'userData' : 'bundled',
      displayedImage,
      userDataPath: processPaths.actualUserDataPath,
      defaultUserDataPath: processPaths.defaultUserDataPath,
    };

    if (!isRestart) {
      await page.locator('.toast').waitFor({ state: 'hidden', timeout: 6500 });
      await page.screenshot({ path: path.join(report.outputDir, `${mode}-initial.png`), fullPage: true });
      const smokePaths = {
        windowId: identity.windowId,
        webContentsId: identity.webContentsId,
        openPaths: [],
        savePath: path.join(fixturesDir, 'exported-logs.txt'),
      };
      const importedImagePath = path.join(fixturesDir, 'custom-reference.png');
      await fs.writeFile(importedImagePath, makeTestPng());
      const dialogProfilePath = path.join(fixturesDir, 'dialog-profile.json');
      const dialogProfile = { ...bootstrap.profile, name: 'Smoke imported profile' };
      await fs.writeFile(dialogProfilePath, `${JSON.stringify(dialogProfile, null, 2)}\n`, 'utf8');
      smokePaths.openPaths.push(importedImagePath, dialogProfilePath);
      await application.evaluate(({ app }, options) => globalThis.__controllerMappingSmoke.setDialogPaths(options), smokePaths);

      const importedImage = await page.evaluate(() => window.mapper.importImage());
      check(importedImage?.dataUrl?.startsWith('data:image/png;base64,'), 'Image import did not return a PNG data URL.');
      check(importedImage.width === 320 && importedImage.height === 180, 'Image import returned unexpected dimensions.', importedImage);
      const userReference = await fs.readFile(path.join(userDataDir, 'reference', 'reference.png'));
      const fixtureBytes = await fs.readFile(importedImagePath);
      check(userReference.equals(fixtureBytes), 'Imported reference image was not atomically persisted as reference.png.');
      report.referenceImageImport = {
        width: importedImage.width,
        height: importedImage.height,
        persisted: true,
        sha256: createHash('sha256').update(userReference).digest('hex'),
      };

      const loadedProfile = await page.evaluate(() => window.mapper.loadProfile());
      check(loadedProfile?.name === 'Smoke imported profile', 'JSON profile dialog import did not return the selected profile.');
      report.profileDialogImport = { name: loadedProfile.name };

      const exportedLogs = await page.evaluate(() => window.mapper.exportLogs('electron-smoke\nread-only and simulated checks\n'));
      check(exportedLogs?.path === smokePaths.savePath, 'Log export returned an unexpected path.', exportedLogs);
      check((await fs.readFile(smokePaths.savePath, 'utf8')).includes('read-only and simulated checks'), 'Log export did not write the requested content.');
      report.logExport = { path: exportedLogs.path, bytes: (await fs.stat(exportedLogs.path)).size };

      // Regression: Electron nativeImage cannot read WebP dimensions on Windows.
      await application.evaluate((_electron, options) => globalThis.__controllerMappingSmoke.setDialogPaths(options), {
        ...smokePaths,
        openPaths: [path.join(root, 'public', 'assets', 'controller-reference.webp')],
      });
      const webpImage = await page.evaluate(() => window.mapper.importImage());
      check(webpImage?.width === 2266 && webpImage?.height === 1488 && webpImage.dataUrl.startsWith('data:image/webp;base64,'),
        'WebP import did not return the reference image with correct dimensions.');
      report.webpImport = { width: webpImage.width, height: webpImage.height, persisted: true };

      const replacementImagePath = path.join(fixturesDir, 'custom-reference-replacement.png');
      await fs.writeFile(replacementImagePath, makeTestPng(240, 140));
      await application.evaluate(({ app }, options) => globalThis.__controllerMappingSmoke.setDialogPaths(options), {
        ...smokePaths,
        openPaths: [replacementImagePath],
      });
      const replacementImage = await page.evaluate(() => window.mapper.importImage());
      check(replacementImage?.width === 240 && replacementImage?.height === 140,
        'Replacing the imported reference image returned unexpected dimensions.', replacementImage);
      const replacedReference = await fs.readFile(path.join(userDataDir, 'reference', 'reference.png'));
      const replacementBytes = await fs.readFile(replacementImagePath);
      check(replacedReference.equals(replacementBytes), 'A second imported reference image did not atomically replace the first.');
      report.referenceImageReplacement = {
        width: replacementImage.width,
        height: replacementImage.height,
        persisted: true,
        sha256: createHash('sha256').update(replacedReference).digest('hex'),
      };

      const detection = await page.evaluate(() => window.mapper.detect());
      check(detection && Array.isArray(detection.controllers) && Array.isArray(detection.devices), 'Read-only detect returned an invalid response.', detection);
      report.detect = {
        controllers: detection.controllers,
        devices: detection.devices,
        backend_api: detection.backend_api,
        backend_error: detection.backend_error,
        device_error: detection.device_error,
        controller_error: detection.controller_error,
      };

      if (detection.controllers.length > 0) {
        const controller = detection.controllers[0].index;
        const liveInput = await page.evaluate((index) => window.mapper.controllerState(index), controller);
        check(liveInput?.connected, 'Detected controller could not be read before simulated start.', liveInput);
        const startResult = await page.evaluate(async ({ profile, controllerIndex }) => window.mapper.start({
          profile,
          controller: controllerIndex,
          mode: 'simulate',
          udid: '',
          calibrated: false,
        }), { profile: bootstrap.profile, controllerIndex: controller });
        check(startResult && startResult.running !== false, 'Simulated mapping did not enter a running phase.', startResult);
        report.simulation = { result: 'started', controller, startStatus: startResult };
        const stopResult = await page.evaluate(() => window.mapper.stop());
        let status = stopResult;
        const stopDeadline = Date.now() + 6000;
        while (!(status && status.running === false && status.phase === 'idle') && Date.now() < stopDeadline) {
          await delay(150);
          status = await page.evaluate(() => window.mapper.getStatus());
        }
        check(status && status.running === false && status.phase === 'idle', 'Simulated stop did not reach idle.', status);
        check(!status.error && !status.sessionWarning && status.releaseSucceeded !== false,
          'Simulated stop did not confirm a clean session release.', status);
        report.simulation.stopStatus = status;
      } else {
        report.simulation = { result: 'skipped', reason: 'No XInput controllers detected; no simulated start was attempted.' };
      }

      await page.locator('.key-grid').getByRole('button', { name: 'A', exact: true }).click();
      await page.getByRole('button', { name: '诊断记录', exact: true }).click();
      await page.getByRole('combobox', { name: '映射采样频率', exact: true }).click();
      await page.getByRole('option', { name: /500 Hz/ }).click();
      await page.screenshot({ path: path.join(report.outputDir, `${mode}-500hz.png`), fullPage: true });
      await page.getByRole('button', { name: '键位映射', exact: true }).click();
      check((await page.locator('.status-metrics').innerText()).includes('500 Hz'), 'The 500 Hz selection did not update the mapping target.');
      const numericX = page.getByRole('spinbutton', { name: 'X' });
      const numericY = page.getByRole('spinbutton', { name: 'Y' });
      await numericX.fill('61.2');
      await numericX.press('Tab');
      await numericY.fill('49.6');
      await numericY.press('Tab');
      const saveButton = page.getByRole('button', { name: '保存修改', exact: true });
      await saveButton.click();
      await page.getByText('配置已保存，下次打开会自动载入。').waitFor({ state: 'visible' });
      const numericSaved = await page.evaluate(() => window.mapper.bootstrap());
      check(Math.abs(numericSaved.profile.buttons.a[0] - 0.612) < 0.002, 'Numeric X edit was not persisted.', numericSaved.profile.buttons.a);
      check(Math.abs(numericSaved.profile.buttons.a[1] - 0.496) < 0.002, 'Numeric Y edit was not persisted.', numericSaved.profile.buttons.a);
      check(numericSaved.profile.poll_hz === 500, '500 Hz setting did not persist through the real backend.');
      report.samplingRate = { selected: 500, saved: numericSaved.profile.poll_hz };

      const savedAfterDrag = await page.evaluate(() => window.mapper.bootstrap());
      report.profilePersistence = {
        numeric: { x: numericSaved.profile.buttons.a[0], y: numericSaved.profile.buttons.a[1] },
        pointerDrag: 'Requires live frames; verified separately with a simulated video source.',
        dialogName: loadedProfile.name,
      };
      await page.screenshot({ path: path.join(report.outputDir, `${mode}-edited.png`), fullPage: true });
    } else {
      const persistedExpected = report.expectedProfile;
      if (persistedExpected) {
        check(bootstrap.profile.name === persistedExpected.name, 'Profile name changed across app restart.');
        check(bootstrap.profile.poll_hz === persistedExpected.poll_hz, 'Sampling rate changed across app restart.');
        for (const axis of [0, 1]) {
          check(Math.abs(bootstrap.profile.buttons.a[axis] - persistedExpected.buttons.a[axis]) < 0.002,
            `Profile button A coordinate ${axis} did not persist across app restart.`, bootstrap.profile.buttons.a);
        }
        report.profileAfterRestart = { name: bootstrap.profile.name, buttonA: bootstrap.profile.buttons.a };
      }
      check(bootstrap.referenceImage.width === report.expectedReferenceImage?.width &&
        bootstrap.referenceImage.height === report.expectedReferenceImage?.height,
        'Imported reference image was not restored after app restart.', report.bootstrap.referenceImage);
      const restoredReferenceBytes = Buffer.from(bootstrap.referenceImage.dataUrl.split(',')[1], 'base64');
      const restoredReferenceHash = createHash('sha256').update(restoredReferenceBytes).digest('hex');
      check(restoredReferenceHash === report.expectedReferenceImage?.sha256,
        'Restarted bootstrap did not return the exact imported reference image.', { restoredReferenceHash, expected: report.expectedReferenceImage });
      report.referenceImageAfterRestart = {
        width: bootstrap.referenceImage.width,
        height: bootstrap.referenceImage.height,
        sha256: restoredReferenceHash,
      };
    }

    const pid = await application.evaluate(() => globalThis.__controllerMappingSmoke.getBackendPid());
    report.backendPid = pid;
    const persistedBootstrap = await page.evaluate(() => window.mapper.bootstrap());
    const persistedReferenceBytes = Buffer.from(persistedBootstrap.referenceImage.dataUrl.split(',')[1], 'base64');
    return {
      application,
      page,
      persistedProfile: isRestart ? null : persistedBootstrap,
      persistedReferenceImage: {
        width: persistedBootstrap.referenceImage.width,
        height: persistedBootstrap.referenceImage.height,
        sha256: createHash('sha256').update(persistedReferenceBytes).digest('hex'),
      },
    };
  } catch (error) {
    report.failure = { message: error.message, details: error.details, stack: error.stack };
    report.result = 'failed';
    report.finishedAt = new Date().toISOString();
    if (page && !page.isClosed()) {
      await page.screenshot({ path: path.join(report.outputDir, `${mode}-${isRestart ? 'restart-' : ''}failure.png`), fullPage: true }).catch(() => {});
    }
    if (application) {
      try {
        await closeApplication(application, page, report);
      } catch (closeError) {
        report.closeFailure = { message: closeError.message, details: closeError.details };
        const forcedClose = await forceCloseApplication(application).catch((forceError) => ({ exited: false, error: forceError.message }));
        report.electronForcedClose = forcedClose;
      }
    }
    throw error;
  } finally {
    report.pageErrors ??= [];
    report.consoleErrors ??= [];
    report.viteOutput = mode === 'dev' ? devUrl : undefined;
  }
}

async function launchConfigured(mode, executablePath, baseOutputDir, devUrl) {
  const report = {
    mode,
    outputDir: baseOutputDir,
    startedAt: new Date().toISOString(),
    pageErrors: [],
    consoleErrors: [],
    steps: [],
  };
  const runId = `${Date.now()}-${process.pid}-${randomUUID().slice(0, 8)}`;
  const userDataDir = path.join(baseOutputDir, `${mode}-user-data-${runId}`);
  const fixturesDir = path.join(baseOutputDir, `${mode}-fixtures-${runId}`);
  const firstRunReport = { ...report, outputDir: baseOutputDir };
  let firstRun = null;
  let restartRun = null;
  let restartReport = null;
  try {
    firstRun = await runInstance({ mode, executablePath, devUrl, report: firstRunReport, userDataDir, fixturesDir, isRestart: false });
    const expectedProfile = firstRun.persistedProfile.profile;
    const expectedReferenceImage = firstRun.persistedReferenceImage;
    await closeApplication(firstRun.application, firstRun.page, firstRunReport);
    firstRun = null;

    restartReport = {
      ...report,
      outputDir: baseOutputDir,
      userDataDir,
      expectedProfile,
      expectedReferenceImage,
      restart: true,
    };
    restartRun = await runInstance({ mode, executablePath, devUrl, report: restartReport, userDataDir, fixturesDir, isRestart: true });
    await closeApplication(restartRun.application, restartRun.page, restartReport);
    restartRun = null;

    Object.assign(report, {
      userDataDir,
      firstRun: firstRunReport,
      restart: restartReport,
      result: 'passed',
      finishedAt: new Date().toISOString(),
    });
  } catch (error) {
    report.failure = { message: error.message, details: error.details, stack: error.stack };
    report.firstRun = firstRunReport;
    report.result = 'failed';
    report.finishedAt = new Date().toISOString();
    report.restart = restartReport;
    error.smokeReport = report;
    throw error;
  } finally {
    if (firstRun?.application) await closeApplication(firstRun.application, firstRun.page, firstRunReport).catch((error) => {
      firstRunReport.closeFailure = error.message;
    });
    if (restartRun?.application) await closeApplication(restartRun.application, restartRun.page, restartReport).catch(async (error) => {
      restartReport.closeFailure = { message: error.message, details: error.details };
      restartReport.electronForcedClose = await forceCloseApplication(restartRun.application).catch((forceError) => ({ exited: false, error: forceError.message }));
    });
    await fs.writeFile(path.join(baseOutputDir, `${mode}-report.json`), `${JSON.stringify(report, null, 2)}\n`, 'utf8');
  }
  return report;
}

async function discoverPackagedExecutable() {
  const candidates = [
    path.join(root, 'release', appVersion, 'win-unpacked', 'Controller Mapping.exe'),
    path.join(root, 'release', 'Controller Mapping.exe'),
  ];
  for (const candidate of candidates) {
    if (await fs.stat(candidate).then((stat) => stat.isFile()).catch(() => false)) return candidate;
  }
  throw new Error('No packaged executable found. Pass its path with --packaged <exe>.');
}

async function main() {
  const args = parseArguments(process.argv.slice(2));
  const outputDir = await chooseOutputDirectory(args.outputDir);
  const topReport = {
    app: 'Controller Mapping',
    version: appVersion,
    outputDir,
    startedAt: new Date().toISOString(),
    runs: [],
    safety: {
      liveStart: 'not called',
      capture: 'not called; no iPad screenshot is read',
      controllerSimulation: 'only attempted when read-only detect reports a controller',
    },
  };
  try {
    topReport.renderer = 'compiled dist/index.html';
    topReport.runs.push(await launchConfigured('dev', electronBinary, outputDir, null));

    if (args.packaged) {
      const executablePath = args.packaged === true ? await discoverPackagedExecutable() : args.packaged;
      check(await fs.stat(executablePath).then((stat) => stat.isFile()).catch(() => false), 'Packaged executable was not found.', executablePath);
      topReport.runs.push(await launchConfigured('packaged', executablePath, outputDir, null));
    }
    topReport.result = 'passed';
  } catch (error) {
    topReport.result = 'failed';
    topReport.failure = { message: error.message, details: error.details, stack: error.stack };
    if (error.smokeReport) topReport.runs.push(error.smokeReport);
    process.exitCode = 1;
  } finally {
    topReport.finishedAt = new Date().toISOString();
    await fs.writeFile(path.join(outputDir, 'report.json'), `${JSON.stringify(topReport, null, 2)}\n`, 'utf8');
    console.log(`Electron smoke result: ${topReport.result}`);
    console.log(`Report: ${path.join(outputDir, 'report.json')}`);
    console.log(`Artifacts: ${outputDir}`);
  }
}

main().catch((error) => {
  console.error(error.stack || error.message);
  process.exitCode = 1;
});
