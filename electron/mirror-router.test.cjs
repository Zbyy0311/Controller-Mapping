'use strict';

const test = require('node:test');
const assert = require('node:assert/strict');
const { EventEmitter } = require('node:events');
const { MirrorRouter } = require('./mirror-router.cjs');

class MockMirrorClient extends EventEmitter {
  constructor(name, order) {
    super();
    this.name = name;
    this.order = order;
    this.status = {
      phase: 'idle',
      running: false,
      devices: [{ id: `${name}-device` }],
      selectedDeviceId: `${name}-device`,
      fps: 0,
    };
    this.calls = [];
  }

  async start(options) {
    this.calls.push(['start', options]);
    this.order.push(`${this.name}.start`);
    this.status = {
      ...this.status,
      phase: 'waiting',
      running: true,
      quality: options?.quality ?? 'sharp',
      receiverName: options?.name ?? 'Controller Mapping',
    };
    this.emit('status', this.status);
    this.emit('log', `${this.name} started`);
    return this.getStatus();
  }

  async restart() {
    this.calls.push(['restart']);
    this.order.push(`${this.name}.restart`);
    const options = {
      quality: this.status.quality ?? 'sharp',
      name: this.status.receiverName ?? 'Controller Mapping',
    };
    if (this.restartGate) await this.restartGate;
    await this.stop();
    if (this.restartError) throw this.restartError;
    return this.start(options);
  }

  async stop() {
    this.calls.push(['stop']);
    this.order.push(`${this.name}.stop`);
    this.status = { ...this.status, phase: 'idle', running: false };
    this.emit('status', this.status);
    return this.getStatus();
  }

  getStatus() { return { ...this.status }; }
  getFrame(afterSequence, deviceId) { return { from: this.name, afterSequence, deviceId }; }
  getAudio(afterSequence, deviceId) { return [{ from: this.name, afterSequence, deviceId }]; }
  selectDevice(id) {
    this.status = { ...this.status, selectedDeviceId: id };
    return this.getStatus();
  }
}

function clients() {
  const order = [];
  const airplay = new MockMirrorClient('airplay', order);
  const usb = new MockMirrorClient('usb', order);
  return { order, airplay, usb, router: new MirrorRouter({ airplay, usb }) };
}

test('defaults to USB and delegates status, frame, audio, selection, and stop through one API', async () => {
  const { airplay, usb, router } = clients();
  const statuses = [];
  const logs = [];
  router.on('status', (status) => statuses.push(status));
  router.on('log', (entry) => logs.push(entry));

  assert.equal(router.getStatus().source, 'usb');
  assert.equal(router.getStatus().audioSupported, false);
  assert.deepEqual(router.getFrame(4, 'usb-device'), { from: 'usb', afterSequence: 4, deviceId: 'usb-device' });
  assert.deepEqual(router.getAudio(5, 'usb-device'), [{ from: 'usb', afterSequence: 5, deviceId: 'usb-device' }]);
  assert.equal(router.selectDevice('usb-selected').source, 'usb');

  const started = await router.start({ udid: 'phone-usb', quality: 'balanced' });
  assert.deepEqual(usb.calls[0], ['start', { quality: 'balanced', udid: 'phone-usb' }]);
  assert.equal(started.source, 'usb');
  assert.equal(started.audioSupported, false);
  assert.ok(statuses.every((status) => status.source === 'usb'));
  assert.deepEqual(logs, ['usb started']);

  const stopped = await router.stop();
  assert.equal(stopped.source, 'usb');
  assert.equal(usb.calls.filter(([method]) => method === 'stop').length, 1);
  assert.equal(airplay.calls.length, 0);
});

test('stops the active AirPlay source before switching and ignores its late events', async () => {
  const { order, airplay, usb, router } = clients();
  const observedLogs = [];
  router.on('log', (entry) => observedLogs.push(entry));

  const wireless = await router.start({ source: 'airplay', quality: 'sharp', name: 'Local Receiver' });
  assert.equal(wireless.source, 'airplay');
  assert.deepEqual(airplay.calls[0], ['start', { quality: 'sharp', name: 'Local Receiver' }]);
  assert.deepEqual(router.getFrame(2), { from: 'airplay', afterSequence: 2, deviceId: undefined });

  const wired = await router.start({ source: 'usb', udid: 'phone-usb' });
  assert.deepEqual(order, ['airplay.start', 'airplay.stop', 'usb.start']);
  assert.equal(wired.source, 'usb');
  assert.equal(router.getStatus().source, 'usb');
  assert.equal(router.getAudio(0)[0].from, 'usb');

  airplay.emit('log', 'late AirPlay event');
  airplay.emit('status', { phase: 'streaming', running: true });
  assert.deepEqual(observedLogs, ['airplay started', 'usb started']);
});

test('stop affects only the currently selected video source', async () => {
  const { airplay, usb, router } = clients();
  await router.start({ source: 'airplay' });
  await router.stop();
  assert.equal(airplay.calls.filter(([method]) => method === 'stop').length, 1);
  assert.equal(usb.calls.length, 0);
  assert.equal(router.getStatus().source, 'airplay');
});

test('rejects an unknown source without stopping the current client', async () => {
  const { usb, router } = clients();
  assert.throws(() => router.start({ source: 'bluetooth' }), /source/u);
  assert.equal(usb.calls.length, 0);
});

test('restarts a background AirPlay receiver without changing active USB video or route status', async () => {
  const { airplay, usb, router } = clients();
  await router.start({ source: 'usb', udid: 'phone-usb', quality: 'native' });
  await airplay.start({ quality: 'balanced', name: 'Saved Receiver' });
  const before = router.getStatus();
  const observed = [];
  router.on('status', status => observed.push(status));

  const restarted = await router.restartAirPlay();

  assert.equal(restarted.source, 'usb');
  assert.equal(router.getStatus().source, 'usb');
  assert.equal(router.getStatus().phase, before.phase);
  assert.equal(router.getStatus().running, true);
  assert.equal(router.getFrame(8).from, 'usb');
  assert.equal(usb.calls.filter(([method]) => method === 'stop').length, 0);
  assert.equal(usb.calls.filter(([method]) => method === 'start').length, 1);
  assert.deepEqual(airplay.calls.slice(-3), [
    ['restart'],
    ['stop'],
    ['start', { quality: 'balanced', name: 'Saved Receiver' }],
  ]);
  assert.ok(observed.every(status => status.source === 'usb'));
});

test('starts an idle AirPlay receiver beside active USB without switching the source', async () => {
  const { airplay, usb, router } = clients();
  await router.start({ source: 'usb', udid: 'phone-usb', quality: 'native' });

  const status = await router.restartAirPlay();

  assert.equal(status.source, 'usb');
  assert.equal(router.getStatus().running, true);
  assert.equal(router.getFrame().from, 'usb');
  assert.equal(usb.calls.filter(([method]) => method === 'stop').length, 0);
  assert.equal(airplay.getStatus().running, true);
  assert.deepEqual(airplay.calls, [
    ['restart'],
    ['stop'],
    ['start', { quality: 'sharp', name: 'Controller Mapping' }],
  ]);
  await router.stopAll();
});

test('deduplicates concurrent AirPlay restarts and shutdown stops both clients', async () => {
  const { airplay, usb, router } = clients();
  await router.start({ source: 'usb', udid: 'phone-usb' });
  await airplay.start({ quality: 'sharp', name: 'Background Receiver' });
  let releaseRestart;
  airplay.restartGate = new Promise(resolve => { releaseRestart = resolve; });

  const firstRestart = router.restartAirPlay();
  const secondRestart = router.restartAirPlay();
  assert.strictEqual(secondRestart, firstRestart);
  await new Promise(resolve => setImmediate(resolve));
  const shutdown = router.stopAll();
  releaseRestart();
  await firstRestart;
  const stopped = await shutdown;

  assert.equal(stopped.source, 'usb');
  assert.equal(usb.getStatus().running, false);
  assert.equal(airplay.getStatus().running, false);
  assert.equal(airplay.calls.filter(([method]) => method === 'restart').length, 1);
  assert.equal(usb.calls.filter(([method]) => method === 'stop').length, 1);
  assert.equal(airplay.calls.filter(([method]) => method === 'stop').length, 2);
  await assert.rejects(router.start({ source: 'usb', udid: 'phone-usb' }), /shutting down/u);
});

test('AirPlay restart failure leaves active USB source untouched', async () => {
  const { airplay, usb, router } = clients();
  await router.start({ source: 'usb', udid: 'phone-usb' });
  await airplay.start({ quality: 'sharp', name: 'Background Receiver' });
  airplay.restartError = new Error('AirPlay Ready timeout');

  await assert.rejects(router.restartAirPlay(), /Ready timeout/u);

  assert.equal(router.getStatus().source, 'usb');
  assert.equal(router.getStatus().running, true);
  assert.equal(router.getFrame().from, 'usb');
  assert.equal(usb.calls.filter(([method]) => method === 'stop').length, 0);
});

test('coerces native quality to sharp for AirPlay while preserving native USB quality', async () => {
  const { airplay, usb, router } = clients();
  const usbStatus = await router.start({ source: 'usb', udid: 'phone-usb', quality: 'native' });
  const airplayStatus = await router.start({ source: 'airplay', quality: 'native' });

  assert.equal(usbStatus.quality, 'native');
  assert.equal(usb.calls[0][1].quality, 'native');
  assert.equal(airplayStatus.quality, 'sharp');
  assert.equal(airplay.calls[0][1].quality, 'sharp');
});

test('a failed USB teardown can be retried before application shutdown', async () => {
  const { usb, router } = clients();
  await router.start({ source: 'usb', udid: 'phone-usb' });
  const stop = usb.stop.bind(usb);
  let attempts = 0;
  usb.stop = async () => {
    if (++attempts === 1) {
      usb.status = { ...usb.status, phase: 'error', error: 'USB cleanup is still pending', running: true };
      return usb.getStatus();
    }
    return stop();
  };
  await assert.rejects(router.stopAll(), /did not stop cleanly/u);
  assert.equal(usb.getStatus().running, true);
  assert.equal(router._closing, false);
  const retried = await router.stopAll();
  assert.equal(retried.running, false);
  assert.equal(attempts, 2);
});
