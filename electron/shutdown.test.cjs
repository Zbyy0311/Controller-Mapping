'use strict';

const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');
const path = require('node:path');

const main = fs.readFileSync(path.join(__dirname, 'main.cjs'), 'utf8');
const shutdownSource = main.slice(main.indexOf('function shutdownApp() {'), main.indexOf('\nmodule.exports = {'));

function fixture() {
  const order = [];
  const context = {
    closePromise: null, isClosing: false, streamSource: null,
    mirrorWindow: null, broadcastWindow: null, floatWindow: null, mainWindow: null,
    backendShutdownPromise: null, logWrite: Promise.resolve(),
    readyToCloseWindow: false, allowWindowClose: false,
    globalShortcut: { unregisterAll() { order.push('shortcuts-release'); } },
    app: { quit() { order.push('quit'); } },
    appendLog: async () => {}, emitEvent(type, event) { order.push([type, event.message]); },
    setTimeout, Date,
    backend: {
      closed: false, dead: false,
      async stop() { order.push('mapping-stop'); return { running: false }; },
      async request() { return { cleanupPending: true }; },
      async shutdown() { order.push('backend-exit'); },
    },
    mirror: { async stopAll() { order.push('media-stop'); } },
  };
  vm.runInNewContext(shutdownSource, context);
  return { context, order };
}

test('exit releases mapping before closing shared USB media and backend', async () => {
  const { context, order } = fixture();
  assert.equal(await context.shutdownApp(), true);
  assert.deepEqual(order, ['mapping-stop', 'media-stop', 'shortcuts-release', 'backend-exit', 'quit']);
});

test('pending media cleanup keeps the owned backend alive and allows another exit attempt', async () => {
  const { context, order } = fixture();
  let attempts = 0;
  context.mirror.stopAll = async () => {
    order.push('media-stop');
    if (++attempts === 1) throw new Error('cleanup still owns tunnel');
  };
  const owned = context.backend;
  assert.equal(await context.shutdownApp(), false);
  assert.strictEqual(context.backend, owned);
  assert.equal(context.isClosing, false);
  assert.equal(context.closePromise, null);
  assert.ok(!order.includes('backend-exit') && !order.includes('quit'));
  assert.equal(await context.shutdownApp(), true);
  assert.equal(attempts, 2);
  assert.ok(order.includes('backend-exit') && order.includes('quit'));
});

test('failed mapping release keeps media and backend owned until it can be retried', async () => {
  const { context, order } = fixture();
  context.backend.stop = async () => { throw new Error('mapping release pending'); };
  assert.equal(await context.shutdownApp(), false);
  assert.ok(!order.includes('media-stop') && !order.includes('backend-exit') && !order.includes('quit'));
  assert.equal(context.isClosing, false);
});

test('an already exited backend does not prevent closing the application', async () => {
  const { context, order } = fixture();
  context.backend.closed = true;
  context.mirror.stopAll = async () => { throw new Error('backend exited'); };
  assert.equal(await context.shutdownApp(), true);
  assert.ok(!order.includes('mapping-stop'));
  assert.ok(order.includes('quit'));
});

test('a completed teardown error is recorded but does not trap the application open', async () => {
  const { context, order } = fixture();
  context.backend.request = async () => ({ cleanupPending: false, cleanupFailed: true, error: 'local close failed' });
  context.mirror.stopAll = async () => { throw new Error('cleanup failed'); };
  assert.equal(await context.shutdownApp(), true);
  assert.ok(order.includes('backend-exit') && order.includes('quit'));
});
