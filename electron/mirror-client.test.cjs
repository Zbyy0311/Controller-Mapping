'use strict';

const test = require('node:test');
const assert = require('node:assert/strict');
const { EventEmitter } = require('node:events');
const childProcess = require('node:child_process');
const net = require('node:net');
const path = require('node:path');
const { MirrorClient } = require('./mirror-client.cjs');
const { HEADER_BYTES, IPC_MAGIC, IPC_VERSION, MessageType } = require('./mirror-protocol.cjs');

function encodeMessage(type, {
  payload = Buffer.alloc(0),
  width = 0,
  height = 0,
  strides = [0, 0, 0],
  planeSizes = [0, 0, 0],
  sampleRate = 0,
  channels = 0,
  bitsPerSample = 0,
  deviceId = '',
  deviceName = '',
  productType = '',
  osVersion = '',
  senderSequence = 0n,
} = {}) {
  const body = Buffer.from(payload);
  const header = Buffer.alloc(HEADER_BYTES);
  header.writeUInt32LE(IPC_MAGIC, 0);
  header.writeUInt16LE(IPC_VERSION, 4);
  header.writeUInt16LE(type, 6);
  header.writeUInt32LE(body.length, 8);
  header.writeUInt32LE(width, 12);
  header.writeUInt32LE(height, 16);
  strides.forEach((value, index) => header.writeUInt32LE(value, 20 + index * 4));
  planeSizes.forEach((value, index) => header.writeUInt32LE(value, 32 + index * 4));
  header.writeUInt32LE(sampleRate, 44);
  header.writeUInt16LE(channels, 48);
  header.writeUInt16LE(bitsPerSample, 50);
  header.writeBigUInt64LE(senderSequence, 52);
  Buffer.from(deviceId, 'utf8').copy(header, 104, 0, 63);
  Buffer.from(deviceName, 'utf8').copy(header, 168, 0, 127);
  Buffer.from(productType, 'utf8').copy(header, 296, 0, 63);
  Buffer.from(osVersion, 'utf8').copy(header, 360, 0, 31);
  return Buffer.concat([header, body]);
}

function video(deviceId, senderSequence = 1n) {
  return encodeMessage(MessageType.VIDEO, {
    payload: Buffer.from(Array.from({ length: 24 }, (_, index) => index)),
    width: 4,
    height: 4,
    strides: [4, 2, 2],
    planeSizes: [16, 4, 4],
    deviceId,
    senderSequence,
  });
}

class FakeServer extends EventEmitter {
  constructor(onConnection) {
    super();
    this.onConnection = onConnection;
    this.listening = false;
    this.closed = false;
  }

  listen(pipePath, callback) {
    this.pipePath = pipePath;
    this.listening = true;
    setImmediate(() => {
      this.emit('listening');
      callback();
    });
  }

  connect(socket) {
    this.onConnection(socket);
  }

  close(callback) {
    this.listening = false;
    this.closed = true;
    if (callback) setImmediate(callback);
  }
}

class FakeSocket extends EventEmitter {
  constructor() {
    super();
    this.destroyed = false;
  }

  setNoDelay() {}

  send(wire) {
    this.emit('data', wire);
  }

  destroy() {
    if (this.destroyed) return;
    this.destroyed = true;
    this.emit('close');
    if (this.onDestroy) this.onDestroy();
  }
}

class FakeChild extends EventEmitter {
  constructor() {
    super();
    this.pid = 1496;
    this.killed = false;
  }

  finish(code = 0, signal = null) {
    this.emit('exit', code, signal);
    this.emit('close', code, signal);
  }

  kill() {
    this.killed = true;
    this.finish(null, 'SIGTERM');
    return true;
  }
}

function installFakes(t) {
  const originalCreateServer = net.createServer;
  const originalSpawn = childProcess.spawn;
  const servers = [];
  const children = [];
  const spawnCalls = [];
  net.createServer = (onConnection) => {
    const server = new FakeServer(onConnection);
    servers.push(server);
    return server;
  };
  childProcess.spawn = (...args) => {
    spawnCalls.push(args);
    const child = new FakeChild();
    children.push(child);
    return child;
  };
  t.after(() => {
    net.createServer = originalCreateServer;
    childProcess.spawn = originalSpawn;
  });
  return { servers, children, spawnCalls };
}

async function readyClient(client, fakes, options) {
  const ready = client.start(options);
  await new Promise((resolve) => setImmediate(resolve));
  const socket = new FakeSocket();
  fakes.servers.at(-1).connect(socket);
  socket.onDestroy = () => fakes.children.at(-1)?.finish(0);
  socket.send(encodeMessage(MessageType.READY));
  await ready;
  return { socket, server: fakes.servers.at(-1), child: fakes.children.at(-1) };
}

async function waitForFixture(predicate) {
  for (let attempt = 0; attempt < 25 && !predicate(); attempt += 1) {
    await new Promise(resolve => setImmediate(resolve));
  }
  assert.equal(predicate(), true, 'fixture condition should become true');
}

test('starts the copied host with isolated ports, reports Ready, and stops through pipe disconnect', async (t) => {
  const fakes = installFakes(t);
  const logs = [];
  const client = new MirrorClient({ runtimeDir: 'C:\\copied-runtime', log: (line) => logs.push(line) });
  const events = [];
  client.on('status', (status) => events.push(status));
  const ready = client.start({ quality: 'sharp' });

  assert.equal(client.getStatus().phase, 'starting');
  assert.equal(client.getStatus().running, false);
  assert.equal(client.getStatus().message, '正在启动 AirPlay 接收器');
  await new Promise((resolve) => setImmediate(resolve));
  const socket = new FakeSocket();
  const server = fakes.servers[0];
  server.connect(socket);
  socket.onDestroy = () => fakes.children[0]?.finish(0);
  socket.send(encodeMessage(MessageType.LOG, { payload: Buffer.from('wireless_host startup') }));
  socket.send(encodeMessage(MessageType.READY));
  await ready;

  const [executable, args, spawnOptions] = fakes.spawnCalls[0];
  assert.equal(path.basename(executable), 'iPhoneMirror.WirelessHost.exe');
  assert.equal(spawnOptions.cwd, path.resolve('C:\\copied-runtime'));
  assert.equal(args[args.indexOf('--mode') + 1], 'mirror');
  assert.equal(args[args.indexOf('--width') + 1], '1920');
  assert.equal(args[args.indexOf('--height') + 1], '1080');
  assert.equal(args[args.indexOf('--fps') + 1], '60');
  assert.equal(args[args.indexOf('--raop-port') + 1], '15001');
  assert.equal(args[args.indexOf('--airplay-port') + 1], '17001');
  assert.equal(client.getStatus().phase, 'waiting');
  assert.equal(client.getStatus().message, '请在 iPad 的“屏幕镜像”中选择 Controller Mapping');
  assert.deepEqual(logs, ['wireless_host startup']);

  const stopped = await client.stop();
  assert.equal(stopped.phase, 'idle');
  assert.equal(stopped.running, false);
  assert.equal(stopped.message, 'AirPlay 接收器未开启');
  assert.equal(fakes.children[0].killed, false);
  assert.equal(server.closed, true);
  assert.ok(events.some((status) => status.phase === 'starting'));
});

test('restart stops the receiver, preserves its name and 60 fps quality, and waits for the next Ready', async (t) => {
  const fakes = installFakes(t);
  const client = new MirrorClient({ runtimeDir: 'C:\\copied-runtime' });
  t.after(() => client.stop());
  const first = await readyClient(client, fakes, { quality: 'sharp', name: 'Saved Receiver' });
  let settled = false;

  const restart = client.restart();
  restart.finally(() => { settled = true; }).catch(() => {});
  assert.strictEqual(client.restart(), restart, 'double clicks share one restart operation');
  await waitForFixture(() => fakes.spawnCalls.length === 2);
  assert.equal(first.socket.destroyed, true);
  assert.equal(fakes.servers.length, 2);
  assert.equal(client.getStatus().phase, 'starting');
  assert.equal(settled, false, 'restart remains pending until the new receiver reports Ready');

  const socket = new FakeSocket();
  fakes.servers[1].connect(socket);
  socket.onDestroy = () => fakes.children[1]?.finish(0);
  assert.equal(settled, false);
  socket.send(encodeMessage(MessageType.READY));
  const status = await restart;

  assert.equal(status.phase, 'waiting');
  assert.equal(status.receiverName, 'Saved Receiver');
  assert.equal(status.quality, 'sharp');
  assert.equal(fakes.spawnCalls.length, 2);
  const args = fakes.spawnCalls[1][1];
  assert.equal(args[args.indexOf('--name') + 1], 'Saved Receiver');
  assert.equal(args[args.indexOf('--fps') + 1], '60');
  await client.stop();
});

test('restart rejects when the replacement receiver exits before Ready', async (t) => {
  const fakes = installFakes(t);
  const client = new MirrorClient({ runtimeDir: 'C:\\copied-runtime' });
  t.after(() => client.stop());
  await readyClient(client, fakes, { quality: 'balanced', name: 'Saved Receiver' });

  const restart = client.restart();
  await waitForFixture(() => fakes.children.length === 2);
  assert.equal(fakes.servers.length, 2);
  fakes.children[1].finish(7);

  await assert.rejects(restart, { code: 'MIRROR_HOST_EXITED' });
  await new Promise(resolve => setImmediate(resolve));
  assert.equal(client.getStatus().phase, 'error');
  assert.equal(client.getStatus().running, false);
  assert.equal(fakes.servers[1].closed, true);
  assert.equal(fakes.spawnCalls[1][1][fakes.spawnCalls[1][1].indexOf('--fps') + 1], '30');
});

test('auto-selects only the first device, returns status from selectDevice, caches fresh video and bounded PCM', async (t) => {
  const fakes = installFakes(t);
  const client = new MirrorClient({ runtimeDir: 'C:\\copied-runtime' });
  const { socket } = await readyClient(client, fakes, { quality: 'balanced' });
  socket.send(encodeMessage(MessageType.CONNECTED, { deviceId: 'ipad-1', deviceName: 'iPad One' }));
  socket.send(encodeMessage(MessageType.DEVICE_INFO, { deviceId: 'ipad-1', productType: 'iPad14,3', osVersion: '18.0' }));
  assert.equal(client.getStatus().selectedDeviceId, 'ipad-1');
  assert.equal(client.getStatus().devices[0].name, 'iPad One');

  socket.send(video('ipad-1', 999999n));
  const served = client.getFrame(0);
  assert.equal(served.sequence, 1);
  assert.ok(served.data instanceof Uint8Array);
  assert.equal(served.data[0], 0);
  assert.equal(client.getStatus().fps, 0);
  assert.equal(client.getStatus().phase, 'streaming');
  assert.equal(client.getStatus().width, 4, 'status reports the decoded frame width rather than receiver capability');
  assert.equal(client.getStatus().height, 4);
  assert.equal(client.getStatus().message, '正在接收 AirPlay 镜像');

  socket.send(video('ipad-1', 2n));
  assert.equal(client.getStatus().droppedFrames, 0, 'a frame already returned by getFrame is not counted as dropped');
  socket.send(video('ipad-1', 3n));
  assert.equal(client.getStatus().droppedFrames, 1, 'an unread frame overwritten by the latest-frame cache is counted');
  assert.equal(client.getFrame(1).sequence, 3);

  socket.send(encodeMessage(MessageType.AUDIO, {
    payload: Buffer.from([1, 2, 3, 4]),
    sampleRate: 48000,
    channels: 2,
    bitsPerSample: 16,
    deviceId: 'ipad-1',
  }));
  const audio = client.getAudio(0);
  assert.equal(audio.length, 1);
  assert.equal(audio[0].sequence, 4);
  assert.deepEqual([...audio[0].data], [1, 2, 3, 4]);
  assert.equal(client.getStatus().phase, 'streaming', 'audio alone does not establish a live video stream');

  socket.send(encodeMessage(MessageType.CONNECTED, { deviceId: 'ipad-2', deviceName: 'iPad Two' }));
  assert.equal(client.getStatus().selectedDeviceId, 'ipad-1', 'a second device does not switch the active selection');
  socket.send(video('ipad-2'));
  const selection = client.selectDevice('ipad-2');
  assert.equal(selection.selectedDeviceId, 'ipad-2');
  assert.equal(selection.fps, 0);
  assert.equal(client.getFrame(), null, 'changing devices clears cached frames until the new device sends one');
  socket.send(encodeMessage(MessageType.AUDIO, {
    payload: Buffer.from([5, 6, 7, 8]), sampleRate: 48000, channels: 2, bitsPerSample: 16, deviceId: 'ipad-2',
  }));
  assert.equal(client.getStatus().phase, 'waiting', 'audio by itself does not mean video is streaming');
  assert.equal(client.getStatus().fps, 0);
  socket.send(video('ipad-2'));
  assert.equal(client.getFrame(6).sequence, 7);

  socket.send(encodeMessage(MessageType.DISCONNECTED, { deviceId: 'ipad-2' }));
  assert.equal(client.getStatus().selectedDeviceId, null);
  assert.equal(client.getStatus().phase, 'waiting');
  assert.equal(client.getFrame(), null);
  await client.stop();

  const next = await readyClient(client, fakes, {});
  next.socket.send(encodeMessage(MessageType.CONNECTED, { deviceId: 'ipad-1' }));
  next.socket.send(video('ipad-1'));
  assert.equal(client.getFrame(7).sequence, 8, 'media sequence remains monotonic across stop and restart');
  await client.stop();
});

test('limits connected devices and retains at most 250 ms of PCM audio', async (t) => {
  const fakes = installFakes(t);
  const client = new MirrorClient({ runtimeDir: 'C:\\copied-runtime' });
  const { socket } = await readyClient(client, fakes, {});
  for (let index = 1; index <= 5; index += 1) {
    socket.send(encodeMessage(MessageType.CONNECTED, { deviceId: `ipad-${index}` }));
  }
  assert.equal(client.getStatus().devices.length, 4);
  assert.equal(client.getStatus().selectedDeviceId, 'ipad-1');

  socket.send(encodeMessage(MessageType.AUDIO, {
    payload: Buffer.alloc(57_600),
    sampleRate: 48000,
    channels: 2,
    bitsPerSample: 16,
    deviceId: 'ipad-1',
  }));
  const chunks = client.getAudio(0);
  assert.equal(chunks.length, 1);
  assert.equal(chunks[0].data.byteLength, 48_000, 'the 300 ms input is trimmed to the latest 250 ms');
  assert.equal(client.getStatus().phase, 'waiting', 'audio-only input remains in waiting');
  await client.stop();
});

test('observed FPS and status heartbeat return to waiting when video becomes stale', async (t) => {
  const fakes = installFakes(t);
  const client = new MirrorClient({ runtimeDir: 'C:\\copied-runtime' });
  const { socket } = await readyClient(client, fakes, {});
  socket.send(encodeMessage(MessageType.CONNECTED, { deviceId: 'ipad-1' }));

  const originalNow = Date.now;
  let now = originalNow() + 1000;
  Date.now = () => now;
  t.after(() => { Date.now = originalNow; });
  socket.send(video('ipad-1'));
  now += 33;
  socket.send(video('ipad-1'));
  assert.ok(client.getStatus().fps > 0);
  assert.equal(client.getStatus().phase, 'streaming');

  now += 1600;
  client._onHeartbeat();
  assert.equal(client.getStatus().fps, 0);
  assert.equal(client.getStatus().phase, 'waiting');
  assert.equal(client.getStatus().frameAgeMs, null);
  await client.stop();
});

test('rejects startup if the host exits before Ready and cleans the pipe server', async (t) => {
  const fakes = installFakes(t);
  const client = new MirrorClient({ runtimeDir: 'C:\\copied-runtime' });
  const start = client.start();
  await new Promise((resolve) => setImmediate(resolve));
  fakes.children[0].finish(7);
  await assert.rejects(start, { code: 'MIRROR_HOST_EXITED' });
  await new Promise((resolve) => setImmediate(resolve));
  assert.equal(client.getStatus().phase, 'error');
  assert.equal(client.getStatus().running, false);
  assert.match(client.getStatus().message, /^AirPlay 接收器出错：/u);
  assert.equal(fakes.servers[0].closed, true);
});

test('closes the pipe and reports malformed frame headers without retaining stale media', async (t) => {
  const fakes = installFakes(t);
  const client = new MirrorClient({ runtimeDir: 'C:\\copied-runtime' });
  const { socket } = await readyClient(client, fakes, {});
  socket.send(encodeMessage(MessageType.CONNECTED, { deviceId: 'ipad-1' }));
  socket.send(video('ipad-1'));
  assert.ok(client.getFrame());

  socket.send(encodeMessage(MessageType.VIDEO, {
    payload: Buffer.alloc(24), width: 4, height: 4,
    strides: [3, 2, 2], planeSizes: [16, 4, 4], deviceId: 'ipad-1',
  }));
  await new Promise((resolve) => setImmediate(resolve));
  assert.equal(socket.destroyed, true);
  assert.equal(client.getStatus().phase, 'error');
  assert.equal(client.getFrame(), null);
  assert.match(client.getStatus().error, /stride/u);
  assert.equal(fakes.children[0].killed, false, 'pipe disconnect lets the host exit before any kill fallback');
});

test('cancels a pending start without spawning after stop closes the listening pipe', async (t) => {
  const fakes = installFakes(t);
  const client = new MirrorClient({ runtimeDir: 'C:\\copied-runtime' });
  const start = client.start();
  const rejected = assert.rejects(start, { code: 'MIRROR_START_CANCELLED' });
  const stopped = await client.stop();
  await rejected;
  await new Promise((resolve) => setImmediate(resolve));
  assert.equal(stopped.phase, 'idle');
  assert.equal(fakes.spawnCalls.length, 0);
  assert.equal(fakes.servers[0].closed, true);
});

test('kills only the owned child when pipe disconnect does not make it exit', async (t) => {
  const fakes = installFakes(t);
  const client = new MirrorClient({ runtimeDir: 'C:\\copied-runtime' });
  const { socket, child } = await readyClient(client, fakes, {});
  socket.onDestroy = null;

  const originalSetTimeout = global.setTimeout;
  global.setTimeout = (callback, delay, ...args) => originalSetTimeout(callback, delay >= 3000 ? 0 : delay, ...args);
  t.after(() => { global.setTimeout = originalSetTimeout; });
  const stopped = await client.stop();

  assert.equal(child.killed, true);
  assert.equal(stopped.phase, 'idle');
  assert.equal(stopped.running, false);
});
