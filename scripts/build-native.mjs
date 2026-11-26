// Build the project-local user-mode capture extension. Never installs drivers.
import fs from 'node:fs/promises';
import path from 'node:path';
import { createHash } from 'node:crypto';
import { spawn } from 'node:child_process';
import { fileURLToPath } from 'node:url';

const root = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..');
const source = path.join(root, 'native/iphonemirror-core');
const build = path.join(root, 'build-native');
const destination = path.join(root, 'vendor/iphonemirror/ControllerMapping.Native.dll');
const stamp = path.join(root, 'vendor/iphonemirror/native-extension.json');
const helper = path.join(root, 'build-tools/native-usb/build-native.ps1');
const digest = createHash('sha256');
const sourceFiles = [];
async function visit(directory) {
  for (const entry of (await fs.readdir(directory, { withFileTypes: true })).sort((a, b) => a.name.localeCompare(b.name))) {
    const file = path.join(directory, entry.name);
    if (entry.isDirectory()) await visit(file);
    else {
      const relative = path.relative(source, file).replaceAll(path.sep, '/');
      const bytes = await fs.readFile(file);
      digest.update(relative).update('\0').update(bytes);
      sourceFiles.push({ path: relative, sha256: createHash('sha256').update(bytes).digest('hex') });
    }
  }
}
await visit(source);
digest.update(await fs.readFile(fileURLToPath(import.meta.url)));
const sourceHash = digest.digest('hex');
const previous = await fs.readFile(stamp, 'utf8').then(JSON.parse).catch(() => null);
if (!process.argv.includes('--force') && previous?.sourceHash === sourceHash) {
  const actual = await fs.readFile(destination).then(bytes => createHash('sha256').update(bytes).digest('hex')).catch(() => null);
  const actualHelper = await fs.readFile(path.join(root, 'vendor/iphonemirror/iPhoneMirror.UsbConfigurationSwitch.exe'))
    .then(bytes => createHash('sha256').update(bytes).digest('hex')).catch(() => null);
  if (actual === previous.sha256 && actualHelper === previous.configurationHelper?.sha256) {
    console.log('Shared native USB capture extension matches its source.');
    process.exit(0);
  }
}
await fs.access(helper).catch(() => { throw new Error('Portable native build tools are missing. See native/README.md. No system installer is started.'); });
await fs.mkdir(build, { recursive: true });
await new Promise((resolve, reject) => {
  const child = spawn('powershell.exe', ['-NoProfile', '-File', helper,
    '-SourceDirectory', source, '-BuildDirectory', build, '-Configuration', 'Release'],
  { cwd: root, windowsHide: true, stdio: 'inherit' });
  child.on('error', reject);
  child.on('exit', code => code === 0 ? resolve() : reject(new Error(`Native capture build/test exited ${code}`)));
});
const output = path.join(build, 'src/Core/ControllerMapping.Native.dll');
const bytes = await fs.readFile(output);
const sha256 = createHash('sha256').update(bytes).digest('hex');
await fs.copyFile(output, destination);
const helperBytes = await fs.readFile(path.join(build, 'src/Core/iPhoneMirror.UsbConfigurationSwitch.exe'));
const helperSha256 = createHash('sha256').update(helperBytes).digest('hex');
await fs.writeFile(path.join(root, 'vendor/iphonemirror/iPhoneMirror.UsbConfigurationSwitch.exe'), helperBytes);
const runtimeManifestPath = path.join(root, 'vendor/iphonemirror/runtime-manifest.json');
const runtimeManifest = JSON.parse(await fs.readFile(runtimeManifestPath, 'utf8'));
const helperEntry = runtimeManifest.files.find(entry => entry.path === 'iPhoneMirror.UsbConfigurationSwitch.exe');
Object.assign(helperEntry, { size: helperBytes.length, sha256: helperSha256,
  source: 'native/iphonemirror-core/src/Core/tools/UsbConfigurationSwitch.cpp' });
await fs.writeFile(runtimeManifestPath, JSON.stringify(runtimeManifest, null, 2) + '\n');
await fs.writeFile(stamp, JSON.stringify({ sourceHash, sha256, bytes: bytes.length,
  apiVersion: 18, sharedMuxApiVersion: 1, builtAt: new Date().toISOString(),
  configurationHelper: { sha256: helperSha256, bytes: helperBytes.length },
  sourceDirectory: 'native/iphonemirror-core', sourceFiles,
  validation: 'native offline fixture tests; no driver operations or physical capture' }, null, 2) + '\n');
console.log(JSON.stringify({ destination, bytes: bytes.length, sha256, hardwareAccess: false }));
