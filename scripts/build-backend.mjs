import { execFileSync, spawn } from 'node:child_process';
import { existsSync } from 'node:fs';
import { mkdir, readFile, writeFile, readdir } from 'node:fs/promises';
import { createHash } from 'node:crypto';
import path from 'node:path';
import { fileURLToPath } from 'node:url';

const root = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..');
const executable = path.join(root, 'build-backend/mapper-backend/mapper-backend.exe');
const source = path.join(root, 'src/controller_mapper/service.py');
const receiptPath = path.join(root, 'build-backend/source-receipt.json');
const sha256 = bytes => createHash('sha256').update(bytes).digest('hex');
async function sourceReceipt() {
  const files = [];
  async function visit(directory) {
    for (const entry of (await readdir(directory, { withFileTypes: true })).sort((a, b) => a.name.localeCompare(b.name))) {
      const file = path.join(directory, entry.name);
      if (entry.isDirectory() && entry.name !== '__pycache__') await visit(file);
      else if (entry.isFile() && entry.name.endsWith('.py')) files.push(file);
    }
  }
  await visit(path.join(root, 'src/controller_mapper'));
  files.push(path.join(root, 'requirements.lock'), path.join(root, 'pyproject.toml'), fileURLToPath(import.meta.url));
  const sources = await Promise.all(files.map(async file => ({ path: path.relative(root, file).replaceAll(path.sep, '/'), sha256: sha256(await readFile(file)) })));
  return { sourceHash: sha256(JSON.stringify(sources)), sources };
}
const expected = await sourceReceipt();
if (!process.argv.includes('--force')) {
  const previous = await readFile(receiptPath, 'utf8').then(JSON.parse).catch(() => null);
  const builtHash = await readFile(executable).then(sha256).catch(() => null);
  if (previous?.sourceHash === expected.sourceHash && previous?.executableSha256 === builtHash) {
    console.log('Bundled mapping backend is up to date.');
    process.exit(0);
  }
}
await mkdir(path.join(root, 'build-backend'), { recursive: true });
// PyInstaller 6.22.3 in this conda-based environment did not collect the
// DLLs that _ctypes, pyexpat, _ssl, _sqlite3, _lzma, _bz2, _zstd and _decimal
// load dynamically. The 0.5.8 package had them; add the exact conda copies
// explicitly so a fresh build does not start with ImportError.
const basePrefix = execFileSync(
  path.join(root, '.venv/Scripts/python.exe'),
  ['-c', 'import sys; print(sys.base_prefix)'],
  { encoding: 'utf8' },
).trim();
const condaBin = path.join(basePrefix, 'Library', 'bin');
const runtimeDlls = [
  'ffi.dll', 'libexpat.dll', 'LIBBZ2.dll', 'liblzma.dll', 'libmpdec-4.dll',
  'sqlite3.dll', 'zstd.dll', 'libssl-3-x64.dll', 'libcrypto-3-x64.dll',
];
for (const name of runtimeDlls) {
  if (!existsSync(path.join(condaBin, name))) {
    throw new Error(`Required packaged runtime DLL is missing: ${path.join(condaBin, name)}`);
  }
}
const args = [
  '-m', 'PyInstaller', '--noconfirm', '--clean', '--onedir', '--console',
  '--name', 'mapper-backend', '--paths', path.join(root, 'src'),
  '--distpath', path.join(root, 'build-backend'), '--workpath', path.join(root, 'build-backend/work'),
  '--specpath', path.join(root, 'build-backend'),
  '--collect-submodules', 'pymobiledevice3', '--collect-data', 'pymobiledevice3',
  '--collect-all', 'pmd_pytcp', '--collect-all', 'pmd_net_addr', '--collect-all', 'pmd_net_proto',
  '--collect-all', 'pytun_pmd3',
  '--collect-all', 'av',
  '--copy-metadata', 'pymobiledevice3', '--copy-metadata', 'developer_disk_image',
  '--exclude-module', 'tkinter', '--exclude-module', 'pytest', '--exclude-module', 'IPython',
  ...runtimeDlls.flatMap(name => ['--add-binary', `${path.join(condaBin, name)};.`]),
  source,
];
const child = spawn(path.join(root, '.venv/Scripts/python.exe'), args, { cwd: root, stdio: 'inherit', windowsHide: true });
child.on('error', error => { console.error(error); process.exitCode = 1; });
child.on('exit', async code => {
  process.exitCode = code ?? 1;
  if (code !== 0) return;
  try {
    if ((await sourceReceipt()).sourceHash !== expected.sourceHash) throw new Error('Backend sources changed during compilation; rebuild before packaging.');
    await writeFile(receiptPath, JSON.stringify({ ...expected, executableSha256: sha256(await readFile(executable)), builtAt: new Date().toISOString() }, null, 2) + '\n');
  } catch (error) { console.error(error); process.exitCode = 1; }
});
