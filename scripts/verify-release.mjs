// Offline release verification: no Electron window, controller read or iPad access.
import fs from 'node:fs/promises';
import path from 'node:path';
import { createHash } from 'node:crypto';
import { createRequire } from 'node:module';
import { fileURLToPath } from 'node:url';
import { spawn } from 'node:child_process';
import { Script } from 'node:vm';

const require = createRequire(import.meta.url);
const asar = require('@electron/asar');
const { Data, NtExecutable, NtExecutableResource, Resource } = require('resedit');
const root = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..');
const metadata = JSON.parse(await fs.readFile(path.join(root, 'package.json'), 'utf8'));
const release = path.join(root, 'release', metadata.version);
const resources = path.join(release, 'win-unpacked', 'resources');
const archive = path.join(resources, 'app.asar');
const extract = name => asar.extractFile(archive, name.replaceAll('/', path.sep));
const checks = [];
function check(name, passed, detail) {
  checks.push({ name, passed, ...(detail === undefined ? {} : { detail }) });
  if (!passed) throw new Error(name);
}
function sha256(bytes) { return createHash('sha256').update(bytes).digest('hex'); }

for (const name of ['main.cjs', 'preload.cjs', 'backend-client.cjs', 'mirror-client.cjs', 'mirror-protocol.cjs', 'profile-migration.cjs', 'stream-source.cjs', 'stream-viewer.html', 'usb-mirror-client.cjs', 'mirror-router.cjs', 'float-window-settings.cjs']) {
  const expected = await fs.readFile(path.join(root, 'electron', name));
  const actual = extract(`electron/${name}`);
  check(`Packaged ${name} matches source`, actual.equals(expected), sha256(actual));
}
const packedMetadata = JSON.parse(extract('package.json').toString('utf8'));
check('Packaged application version', packedMetadata.version === metadata.version, packedMetadata.version);
check('WebSocket production dependency is bundled', !!extract('node_modules/ws/index.js').length);
for (const name of ['index.html', ...(await fs.readdir(path.join(root, 'dist/assets'))).map(name => `assets/${name}`)]) {
  const expected = await fs.readFile(path.join(root, 'dist', name));
  check(`Compiled renderer ${name}`, extract(`dist/${name}`).equals(expected));
}
const html = await fs.readFile(path.join(root, 'electron/stream-viewer.html'), 'utf8');
for (const name of ['icon.png', 'icon-32.png']) {
  check(`Application icon ${name} matches source`, extract(`dist/assets/${name}`).equals(await fs.readFile(path.join(root, 'public/assets', name))));
}
const iconFile = Data.IconFile.from(await fs.readFile(path.join(root, 'build-assets/icon.ico')));
const executableResources = NtExecutableResource.from(NtExecutable.from(await fs.readFile(path.join(release, 'win-unpacked', 'Controller Mapping.exe'))));
const iconGroup = Resource.IconGroupEntry.fromEntries(executableResources.entries).find(group => group.id === 1);
const executableIcons = iconGroup?.getIconItemsFromEntries(executableResources.entries) ?? [];
check('Windows executable embeds every selected ICO frame', executableIcons.length === iconFile.icons.length &&
  iconFile.icons.every(({ data }) => data.isRaw() && executableIcons.some(icon => icon.isRaw() && Buffer.from(icon.bin).equals(Buffer.from(data.bin)))));
check('Windows icon includes small and large desktop sizes',
  [16, 20, 24, 32, 40, 48, 64, 96, 128, 256].every(size => iconFile.icons.some(({ data }) => data.width === size && data.height === size)));
new Script(html.match(/<script>([\s\S]*?)<\/script>/u)[1]);
check('Stream viewer JavaScript parses', true);

const profileName = 'nba2k-allstar-mini6-controller-layout.json';
const profileBytes = await fs.readFile(path.join(root, 'profiles', profileName));
check('Default calibration matches source', (await fs.readFile(path.join(resources, 'profiles', profileName))).equals(profileBytes), sha256(profileBytes));
const manifest = JSON.parse(await fs.readFile(path.join(root, 'vendor/iphonemirror/runtime-manifest.json'), 'utf8'));
for (const entry of manifest.files) {
  const actual = await fs.readFile(path.join(resources, 'mirror-runtime', entry.path));
  check(`Copied receiver ${entry.path}`, sha256(actual) === entry.sha256);
}
const nativeExtension = JSON.parse(await fs.readFile(path.join(root, 'vendor/iphonemirror/native-extension.json'), 'utf8'));
check('Shared native USB extension matches its build receipt',
  sha256(await fs.readFile(path.join(resources, 'mirror-runtime/ControllerMapping.Native.dll'))) === nativeExtension.sha256);
check('Shared native USB extension version', nativeExtension.apiVersion === 18 && nativeExtension.sharedMuxApiVersion === 1);
check('Shared native USB corresponding sources match their receipt',
  (await Promise.all(nativeExtension.sourceFiles.map(async entry =>
    sha256(await fs.readFile(path.join(resources, 'native-source', entry.path))) === entry.sha256))).every(Boolean));
const backendPath = path.join(resources, 'backend/mapper-backend.exe');
check('Frozen backend matches build output', (await fs.readFile(backendPath)).equals(await fs.readFile(path.join(root, 'build-backend/mapper-backend/mapper-backend.exe'))));
const backendReceipt = JSON.parse(await fs.readFile(path.join(root, 'build-backend/source-receipt.json'), 'utf8'));
check('Frozen backend receipt matches current source inputs',
  (await Promise.all(backendReceipt.sources.map(async entry => sha256(await fs.readFile(path.join(root, entry.path))) === entry.sha256))).every(Boolean) &&
  sha256(await fs.readFile(backendPath)) === backendReceipt.executableSha256);
const wintunRelative = 'backend/_internal/pytun_pmd3/wintun/bin/amd64/wintun.dll';
const wintun = await fs.readFile(path.join(resources, wintunRelative));
check('USB tunnel runtime DLL matches installed dependency', wintun.equals(await fs.readFile(path.join(root, '.venv/Lib/site-packages/pytun_pmd3/wintun/bin/amd64/wintun.dll'))));
for (const name of ['iPhoneMirror.UsbConfigurationSwitch.exe', 'libusb0.dll']) {
  check(`Native USB helper ${name} accompanies the backend`, (await fs.readFile(path.join(resources, 'backend', name))).equals(await fs.readFile(path.join(root, 'vendor/iphonemirror', name))));
}
const requests = [
  { id: 1, method: 'ping' },
  { id: 2, method: 'validate_profile', params: { profile: JSON.parse(profileBytes.toString('utf8')) } },
  { id: 7, method: 'validate_profile', params: { profile: { ...JSON.parse(profileBytes.toString('utf8')), poll_hz: 500 } } },
  { id: 3, method: 'status' },
  { id: 4, method: 'reset_touches' },
  { id: 6, method: 'usb_mirror_status' },
  { id: 5, method: 'shutdown' },
];
const stdout = await new Promise((resolve, reject) => {
  const child = spawn(backendPath, [], { windowsHide: true, stdio: ['pipe', 'pipe', 'pipe'], env: { ...process.env, PYTHONUTF8: '1', PYTHONIOENCODING: 'utf-8' } });
  let output = '', errorOutput = '';
  const timeout = setTimeout(() => { child.kill(); reject(new Error('Owned offline backend did not exit within 15 seconds.')); }, 15_000);
  child.stdout.setEncoding('utf8'); child.stderr.setEncoding('utf8');
  child.stdout.on('data', chunk => { output += chunk; });
  child.stderr.on('data', chunk => { errorOutput += chunk; });
  child.on('error', error => { clearTimeout(timeout); reject(error); });
  child.on('close', code => { clearTimeout(timeout); if (code === 0) resolve(output); else reject(new Error(`Offline backend exited ${code}: ${errorOutput}`)); });
  child.stdin.end(requests.map(request => JSON.stringify(request)).join('\n') + '\n');
});
const responses = new Map(stdout.trim().split(/\r?\n/u).map(line => JSON.parse(line)).filter(line => line.id).map(line => [line.id, line]));
check('Frozen backend version', responses.get(1)?.result?.version === metadata.version, responses.get(1));
check('Frozen backend validates calibration', !!responses.get(2)?.result?.left_stick);
check('Frozen backend accepts 500 Hz profiles', responses.get(7)?.result?.poll_hz === 500, responses.get(7));
check('Offline backend remains idle', responses.get(3)?.result?.running === false);
check('Recovery RPC exists and rejects idle operation', responses.get(4)?.error?.code === 'not_running');
check('USB mirror RPC is present and idle', responses.get(6)?.result?.source === 'usb' && responses.get(6)?.result?.running === false);
check('Frozen backend shuts down normally', responses.get(5)?.result?.running === false);
const nativeRuntime = await new Promise((resolve, reject) => {
  const child = spawn(backendPath, ['--native-usb-worker', '--runtime-only'], {
    windowsHide: true, stdio: ['pipe', 'pipe', 'pipe'],
    env: { ...process.env, PYTHONUTF8: '1', PYTHONIOENCODING: 'utf-8' },
  });
  let output = '', diagnostic = '';
  const timeout = setTimeout(() => { child.kill(); reject(new Error('Offline native runtime validation timed out.')); }, 15_000);
  child.stdout.setEncoding('utf8'); child.stderr.setEncoding('utf8');
  child.stdout.on('data', chunk => { output += chunk; });
  child.stderr.on('data', chunk => { diagnostic += chunk; });
  child.on('error', error => { clearTimeout(timeout); reject(error); });
  child.on('close', code => {
    clearTimeout(timeout);
    if (code !== 0) reject(new Error(`Native runtime validation exited ${code}: ${diagnostic}`));
    else { try { resolve(JSON.parse(output)); } catch (error) { reject(error); } }
  });
  child.stdin.end();
});
check('Frozen native worker loads shared mux extension without enumerating or capturing',
  nativeRuntime.apiVersion === 18 && nativeRuntime.sharedMuxApiVersion === 1 &&
  nativeRuntime.runtimeAvailable === true && nativeRuntime.deviceEnumerated === false &&
  nativeRuntime.captureStarted === false && nativeRuntime.configurationChanged === false, nativeRuntime);

const installer = `Controller-Mapping-${metadata.version}-Setup.exe`;
const installerBytes = await fs.readFile(path.join(release, installer));
const hash = sha256(installerBytes);
await fs.writeFile(path.join(release, 'SHA256SUMS.txt'), `${hash}  ${installer}\n`);
await fs.writeFile(path.join(release, 'verification.json'), JSON.stringify({
  version: metadata.version, verifiedAt: new Date().toISOString(), scope: 'offline package and backend validation',
  hardwareAccess: { controllerRead: false, iPadSession: false, touchSend: false, electronWindow: false },
  liveUiAndGameValidation: 'not established by offline tests; native USB video remains at 0 frames; separate WDM shared mux, pairing and CoreDevice diagnostics succeeded, documented in docs/NATIVE_USB_WDM_059.md; compatible USB results are in docs/USB_QUALITY_052.md',
  installer: { name: installer, bytes: installerBytes.length, sha256: hash }, checks,
}, null, 2) + '\n');
console.log(JSON.stringify({ version: metadata.version, passed: checks.length, installerBytes: installerBytes.length, sha256: hash, hardwareAccess: false }));
