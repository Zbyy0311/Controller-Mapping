'use strict';

const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');

const preloadSource = fs.readFileSync(path.join(__dirname, 'preload.cjs'), 'utf8');

function loadPreload() {
  let exposedMapper;
  const calls = [];
  const ipcRenderer = {
    invoke(channel, ...args) {
      // Match Electron's structured-clone boundary so a React event fails here.
      const clonedArgs = structuredClone(args);
      calls.push({ channel, args: clonedArgs });
      return Promise.resolve();
    },
    on() {},
    removeListener() {},
  };
  const contextBridge = {
    exposeInMainWorld(name, value) {
      assert.equal(name, 'mapper');
      exposedMapper = value;
    },
  };

  vm.runInNewContext(preloadSource, {
    require: (specifier) => {
      assert.equal(specifier, 'electron');
      return { contextBridge, ipcRenderer };
    },
  }, { filename: path.join(__dirname, 'preload.cjs') });

  return { mapper: exposedMapper, calls };
}

test('window controls ignore click events before invoking Electron IPC', async () => {
  const { mapper, calls } = loadPreload();
  const reactMouseEvent = {
    nativeEvent: { target: { nodeType: 1 } },
    preventDefault() {},
  };
  const controls = [
    ['minimize', 'window:minimize'],
    ['toggleMaximize', 'window:toggle-maximize'],
    ['close', 'window:close'],
    ['toggleFullscreen', 'window:toggle-fullscreen'],
    ['exitFullscreen', 'window:exit-fullscreen'],
    ['getFullscreen', 'window:get-fullscreen'],
  ];

  await Promise.all(controls.map(([method]) => mapper[method](reactMouseEvent)));

  assert.deepEqual(calls, controls.map(([, channel]) => ({ channel, args: [] })));
});

test('ordinary mapper IPC methods continue forwarding their payloads', async () => {
  const { mapper, calls } = loadPreload();
  const payload = { controller: 2 };

  await mapper.controllerState(payload);

  assert.deepEqual(calls, [{ channel: 'mapper:controller-state', args: [payload] }]);
});
