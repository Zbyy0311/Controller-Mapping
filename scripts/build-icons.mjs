// Keep Windows, browser and in-app branding derived from the selected PNG master.
import fs from 'node:fs/promises';
import os from 'node:os';
import path from 'node:path';
import { createRequire } from 'node:module';
import { fileURLToPath } from 'node:url';
import { _electron } from 'playwright';

const require = createRequire(import.meta.url);
const root = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..');
const directory = await fs.mkdtemp(path.join(os.tmpdir(), 'controller-mapping-icons-'));
const launcher = path.join(directory, 'render.cjs');
await fs.writeFile(launcher, `const {app,BrowserWindow}=require('electron');
app.setPath('userData',${JSON.stringify(path.join(directory, 'profile'))});
app.whenReady().then(()=>{new BrowserWindow({show:false,width:1024,height:1024,webPreferences:{sandbox:true,contextIsolation:true,nodeIntegration:false}}).loadURL('about:blank');});
app.on('window-all-closed',()=>app.quit());\n`);

const sourcePath = 'build-assets/icon-source.png';
const imageUrl = `data:image/png;base64,${(await fs.readFile(path.join(root, sourcePath))).toString('base64')}`;
const application = await _electron.launch({ executablePath: require('electron'), args: [launcher], env: { ...process.env } });
try {
  const page = await application.firstWindow();
  const frames = [];
  for (const size of [16, 20, 24, 32, 40, 48, 64, 96, 128, 256, 512, 1024]) {
    const png = await page.evaluate(async ({ imageUrl, size }) => {
      const asset = new Image();
      asset.src = imageUrl;
      await asset.decode();
      const canvas = document.createElement('canvas');
      // Supersample small sizes to preserve clear silhouettes and smooth corners.
      const scale = size < 256 ? 4 : 1;
      canvas.width = canvas.height = size * scale;
      canvas.getContext('2d').drawImage(asset, 0, 0, canvas.width, canvas.height);
      const target = document.createElement('canvas');
      target.width = target.height = size;
      const context = target.getContext('2d');
      context.imageSmoothingEnabled = true;
      context.imageSmoothingQuality = 'high';
      context.drawImage(canvas, 0, 0, size, size);
      return target.toDataURL('image/png').split(',')[1];
    }, { imageUrl, size });
    const bytes = Buffer.from(png, 'base64');
    await fs.writeFile(path.join(directory, `icon-${size}.png`), bytes);
    if (size <= 256) frames.push({ size, bytes });
    if (size === 512) await fs.writeFile(path.join(root, 'public/assets/icon.png'), bytes);
    if (size === 32) await fs.writeFile(path.join(root, 'public/assets/icon-32.png'), bytes);
  }
  const header = Buffer.alloc(6 + frames.length * 16);
  header.writeUInt16LE(1, 2);
  header.writeUInt16LE(frames.length, 4);
  let offset = header.length;
  frames.forEach(({ size, bytes }, index) => {
    const entry = 6 + index * 16;
    header[entry] = header[entry + 1] = size === 256 ? 0 : size;
    header.writeUInt16LE(1, entry + 4);
    header.writeUInt16LE(32, entry + 6);
    header.writeUInt32LE(bytes.length, entry + 8);
    header.writeUInt32LE(offset, entry + 12);
    offset += bytes.length;
  });
  await fs.writeFile(path.join(root, 'build-assets/icon.ico'), Buffer.concat([header, ...frames.map(frame => frame.bytes)]));
  console.log(JSON.stringify({ source: sourcePath, windowsSizes: frames.map(frame => frame.size), previews: directory }));
} finally {
  await application.close();
}
