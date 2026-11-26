'use strict';

const test = require('node:test');
const assert = require('node:assert/strict');
const net = require('node:net');
const { UsbMirrorClient } = require('./usb-mirror-client.cjs');

function encodePacket(kind, metadata, payload = Buffer.alloc(0), { flags = 0, version = 1, magic = 'CMU1' } = {}) {
  const meta = Buffer.from(JSON.stringify(metadata), 'utf8');
  const data = Buffer.from(payload);
  const header = Buffer.alloc(16);
  header.write(magic, 0, 4, 'ascii');
  header.writeUInt8(version, 4);
  header.writeUInt8(kind, 5);
  header.writeUInt16LE(flags, 6);
  header.writeUInt32LE(meta.length, 8);
  header.writeUInt32LE(data.length, 12);
  return Buffer.concat([header, meta, data]);
}

function videoPacket(sequence, overrides = {}) {
  const metadata = {
    sequence,
    deviceId: 'usb:usb-phone-1',
    width: 4,
    height: 4,
    strides: [4, 2, 2],
    planeSizes: [16, 4, 4],
    fullRange: true,
    receivedAt: 123,
    ...overrides,
  };
  return encodePacket(2, metadata, Buffer.from(Array.from({ length: 24 }, (_, index) => index)));
}

function listen(server) {
  return new Promise((resolve, reject) => {
    server.once('error', reject);
    server.listen(0, '127.0.0.1', () => {
      server.removeListener('error', reject);
      resolve(server.address().port);
    });
  });
}

function close(server) {
  if (!server.listening) return Promise.resolve();
  return new Promise((resolve) => server.close(() => resolve()));
}

async function waitFor(predicate, message = 'condition was not reached') {
  const deadline = Date.now() + 2_000;
  while (Date.now() < deadline) {
    if (predicate()) return;
    await new Promise((resolve) => setTimeout(resolve, 5));
  }
  assert.fail(message);
}

function makeStatus() {
  return {
    phase: 'waiting',
    running: true,
    devices: [{ id: 'usb:usb-phone-1', name: 'Mock USB phone' }],
    selectedDeviceId: 'usb:usb-phone-1',
    width: 0,
    height: 0,
    fps: 0,
    receivedFrames: 0,
    droppedFrames: 0,
    frameAgeMs: null,
  };
}

test('authenticates over loopback and parses fragmented/coalesced status, I420, and bounded PCM packets', async (t) => {
  let authenticatedLine = '';
  let peerAddress = '';
  const server = net.createServer((socket) => {
    socket.on('error', () => {}); // Client stop intentionally destroys its loopback socket.
    peerAddress = socket.remoteAddress;
    let input = '';
    socket.on('data', (chunk) => {
      input += chunk.toString('utf8');
      const newline = input.indexOf('\n');
      if (newline < 0) return;
      authenticatedLine = input.slice(0, newline);
      const waiting = encodePacket(1, { ...makeStatus(), phase: 'waiting', source: 'usb', audioSupported: true });
      const firstBatch = Buffer.concat([waiting, videoPacket(41)]);
      // Split the header, metadata, planes, and following packet boundaries.
      for (const [start, end] of [[0, 3], [3, 16], [16, 29], [29, 77], [77, 104], [104, firstBatch.length]]) {
        socket.write(firstBatch.subarray(start, end));
      }
      setTimeout(() => {
        const streaming = encodePacket(1, { ...makeStatus(), phase: 'streaming', source: 'usb', audioSupported: true });
        const audioData = Buffer.alloc(57_600, 7); // 300 ms of stereo PCM16 at 48 kHz.
        const audio = encodePacket(3, {
          sequence: 43,
          deviceId: 'usb:usb-phone-1',
          sampleRate: 48_000,
          channels: 2,
          bitsPerSample: 16,
        }, audioData);
        socket.write(Buffer.concat([streaming, videoPacket(42), audio]));
      }, 100);
    });
  });
  const port = await listen(server);
  t.after(() => close(server));
  const calls = [];
  const client = new UsbMirrorClient({
    request: async (method, params, options) => {
      calls.push({ method, params, options });
      if (method === 'usb_mirror_start') {
        return { port, token: 'mock-secret-token', status: makeStatus(), host: '192.0.2.10' };
      }
      return { ...makeStatus(), phase: 'idle', running: false, devices: [], selectedDeviceId: null };
    },
  });
  t.after(async () => {
    await client.stop();
    await close(server);
  });
  const statuses = [];
  const logs = [];
  client.on('status', (status) => statuses.push(status));
  client.on('log', (entry) => logs.push(entry));

  const started = await client.start({ udid: 'usb-phone-1', quality: 'balanced' });
  await waitFor(() => authenticatedLine.length > 0, 'client did not send the authentication line');
  assert.equal(calls[0].method, 'usb_mirror_start');
  assert.deepEqual(calls[0].params, { udid: 'usb-phone-1', quality: 'balanced' });
  assert.equal(calls[0].options.timeoutMs, 15_000);
  assert.deepEqual(JSON.parse(authenticatedLine), { token: 'mock-secret-token' });
  assert.ok(peerAddress === '127.0.0.1' || peerAddress === '::ffff:127.0.0.1');
  assert.equal(started.source, 'usb');
  assert.equal(started.audioSupported, false, 'USB audio support remains explicitly disabled in status');
  assert.equal(started.selectedDeviceId, 'usb:usb-phone-1');
  assert.equal(client.selectDevice('usb:usb-phone-1').selectedDeviceId, 'usb:usb-phone-1');

  await waitFor(() => client.getStatus().receivedFrames === 1);
  assert.equal(client.getStatus().phase, 'waiting', 'a received frame does not invent a streaming phase');
  await waitFor(() => client._frame?.sourceSequence === 42);
  const frame = client.getFrame(0);
  assert.equal(frame.sequence, 2, 'media sequence is local and remains safe across protocol sessions');
  assert.equal(frame.sourceSequence, 42);
  assert.equal(frame.deviceId, 'usb:usb-phone-1');
  assert.equal(frame.receivedAt === 123, false, 'remote receivedAt is overwritten by the local receive time');
  assert.ok(frame.receivedAt <= Date.now());
  assert.equal(frame.fullRange, true);
  assert.equal(frame.data.length, 24);
  assert.equal(client.getStatus().droppedFrames, 1, 'the latest-frame slot drops an unread replaced frame');
  assert.equal(client.getStatus().phase, 'streaming');
  assert.equal(Number.isFinite(client.getStatus().fps), true, 'FPS is measured from receive timestamps');

  const chunks = client.getAudio(0);
  assert.equal(chunks.length, 1);
  assert.equal(chunks[0].data.byteLength, 48_000, 'PCM history is capped to the latest 250 ms');
  assert.deepEqual([...chunks[0].data.subarray(0, 4)], [7, 7, 7, 7]);
  assert.ok(statuses.some((status) => status.source === 'usb'));
  assert.ok(logs.some((entry) => entry.includes('authenticated')));

  const stopped = await client.stop();
  assert.equal(stopped.phase, 'idle');
  assert.equal(stopped.selectedDeviceId, null);
  assert.equal(calls.filter((call) => call.method === 'usb_mirror_stop').length, 1);
  assert.equal(calls.at(-1).options.timeoutMs, 35_000);
});

test('stop cancels a pending start and orders broker stop after the start RPC settles', async () => {
  let resolveStart;
  const calls = [];
  const stopOptions = [];
  const client = new UsbMirrorClient({
    request: (method, params, options) => {
      calls.push(method);
      if (method === 'usb_mirror_start') return new Promise((resolve) => { resolveStart = resolve; });
      stopOptions.push(options);
      return Promise.resolve({ phase: 'idle' });
    },
  });

  const starting = client.start({ udid: 'cancel-me' });
  await new Promise((resolve) => setImmediate(resolve));
  assert.deepEqual(calls, ['usb_mirror_start']);
  const stopping = client.stop();
  await assert.rejects(starting, { code: 'USB_MIRROR_START_CANCELLED' });
  assert.deepEqual(calls, ['usb_mirror_start'], 'stop waits for the in-flight start RPC before stopping the broker');
  resolveStart({ port: 1, token: 'late-token', status: makeStatus() });
  const status = await stopping;
  assert.deepEqual(calls, ['usb_mirror_start', 'usb_mirror_stop']);
  assert.equal(stopOptions.length, 1);
  assert.equal(stopOptions[0].timeoutMs, 35_000);
  assert.equal(status.phase, 'idle');
});

test('start returns after loopback authentication without waiting for a video frame', async (t) => {
  const sockets = new Set();
  const server = net.createServer((socket) => {
    sockets.add(socket);
    socket.once('close', () => sockets.delete(socket));
    socket.on('error', () => {});
    // Intentionally send neither status nor media: the UI can enter starting now.
  });
  const port = await listen(server);
  const calls = [];
  const client = new UsbMirrorClient({
    request: async (method, params, options) => {
      calls.push({ method, options });
      return method === 'usb_mirror_start'
        ? { port, token: 'quick-token', status: { ...makeStatus(), phase: 'starting', message: 'Opening USB capture' } }
        : { ...makeStatus(), phase: 'idle', running: false };
    },
  });
  t.after(async () => {
    try { await client.stop(); }
    finally {
      for (const socket of sockets) socket.destroy();
      await close(server);
    }
  });

  let timer;
  const result = await Promise.race([
    client.start({ udid: 'usb-phone-1' }),
    new Promise((resolve) => { timer = setTimeout(() => resolve(null), 1_000); }),
  ]);
  clearTimeout(timer);
  assert.ok(result, 'start should not wait for the first video frame');
  assert.equal(result.phase, 'starting', 'the broker phase is preserved until its status changes');
  assert.equal(result.message, 'Opening USB capture');
  assert.equal(client.getFrame(), null);
  assert.equal(calls[0].method, 'usb_mirror_start');
});

test('stop keeps the active running status until the broker confirms video lease release', async (t) => {
  const sockets = new Set();
  const server = net.createServer((socket) => {
    sockets.add(socket);
    socket.once('close', () => sockets.delete(socket));
    socket.on('error', () => {});
  });
  const port = await listen(server);
  let releaseStop;
  const client = new UsbMirrorClient({
    request: async (method) => {
      if (method === 'usb_mirror_start') {
        return { port, token: 'slow-stop-token', status: { ...makeStatus(), phase: 'waiting' } };
      }
      return new Promise((resolve) => { releaseStop = resolve; });
    },
  });
  let stopCompleted = false;
  t.after(async () => {
    if (!stopCompleted) {
      const cleanupStop = client.stop();
      await waitFor(() => typeof releaseStop === 'function');
      releaseStop({ ...makeStatus(), phase: 'idle', running: false, selectedDeviceId: null });
      await cleanupStop;
    }
    for (const socket of sockets) socket.destroy();
    await close(server);
  });

  await client.start({ udid: 'usb-phone-1' });
  const stopping = client.stop();
  await waitFor(() => typeof releaseStop === 'function');
  assert.equal(client.getStatus().phase, 'waiting');
  assert.equal(client.getStatus().running, true, 'do not report release before the broker finishes closing media');
  assert.match(client.getStatus().message, /正在停止/u);

  releaseStop({ ...makeStatus(), phase: 'idle', running: false, selectedDeviceId: null });
  const stopped = await stopping;
  stopCompleted = true;
  assert.equal(stopped.phase, 'idle');
  assert.equal(stopped.running, false);
});

test('a late cancelled start cannot connect after stop or overwrite the following session', async (t) => {
  let connections = 0;
  const expectedUdidByToken = new Map();
  const authenticatedUdids = [];
  const sockets = new Set();
  const server = net.createServer((socket) => {
    connections += 1;
    sockets.add(socket);
    socket.once('close', () => sockets.delete(socket));
    socket.on('error', () => {}); // Client stop intentionally destroys its loopback socket.
    let input = '';
    socket.on('data', (chunk) => {
      input += chunk.toString('utf8');
      const newline = input.indexOf('\n');
      if (newline < 0) return;
      let auth;
      try { auth = JSON.parse(input.slice(0, newline)); }
      catch { socket.destroy(); return; }
      const udid = expectedUdidByToken.get(auth.token);
      if (!udid) { socket.destroy(); return; }
      authenticatedUdids.push(udid);
      socket.write(encodePacket(1, {
        ...makeStatus(),
        selectedDeviceId: `usb:${udid}`,
        devices: [{ id: `usb:${udid}` }],
      }));
    });
  });
  const port = await listen(server);

  let resolveFirstStart;
  let startCount = 0;
  const calls = [];
  const client = new UsbMirrorClient({
    request: async (method, params) => {
      if (method === 'usb_mirror_start') {
        startCount += 1;
        calls.push(`start:${params.udid}`);
        const token = `token-${params.udid}`;
        expectedUdidByToken.set(token, params.udid);
        if (startCount === 1) return new Promise((resolve) => { resolveFirstStart = resolve; });
        return {
          port,
          token,
          status: { ...makeStatus(), selectedDeviceId: `usb:${params.udid}`, devices: [{ id: `usb:${params.udid}` }] },
        };
      }
      calls.push('stop');
      return { ...makeStatus(), phase: 'idle', running: false, devices: [], selectedDeviceId: null };
    },
  });
  t.after(async () => {
    try { await client.stop(); }
    finally {
      for (const socket of sockets) socket.destroy();
      await close(server);
    }
  });

  const firstStart = client.start({ udid: 'first-device' });
  await new Promise((resolve) => setImmediate(resolve));
  const stopping = client.stop();
  const secondStart = client.start({ udid: 'second-device' });
  const firstRejected = assert.rejects(firstStart, { code: 'USB_MIRROR_START_CANCELLED' });

  expectedUdidByToken.set('late-token', 'first-device');
  resolveFirstStart({ port, token: 'late-token', status: { ...makeStatus(), selectedDeviceId: 'usb:first-device' } });
  await firstRejected;
  await stopping;
  const active = await secondStart;
  assert.deepEqual(calls, ['start:first-device', 'stop', 'start:second-device']);
  assert.equal(connections, 1, 'only the replacement session opens a TCP connection');
  await waitFor(() => authenticatedUdids.length === 1, 'the replacement session did not authenticate its own token');
  assert.deepEqual(authenticatedUdids, ['second-device'], 'the stream status belongs to the authenticated token');
  assert.equal(active.selectedDeviceId, 'usb:second-device');
  assert.equal(client.getStatus().phase, 'waiting');
  await client.stop();
});

test('rejects invalid flags, closes the stream, and performs one best-effort broker cleanup', async (t) => {
  let cleanupCount = 0;
  const server = net.createServer((socket) => {
    let input = '';
    socket.on('data', (chunk) => {
      input += chunk.toString('utf8');
      if (!input.includes('\n')) return;
      const malformed = encodePacket(1, makeStatus(), Buffer.alloc(0), { flags: 1 });
      socket.write(malformed);
    });
  });
  const port = await listen(server);
  t.after(() => close(server));
  const client = new UsbMirrorClient({
    request: async (method) => {
      if (method === 'usb_mirror_start') return { port, token: 'token', status: makeStatus() };
      cleanupCount += 1;
      return { phase: 'idle' };
    },
  });

  await client.start({ udid: 'usb-phone-1' });
  await waitFor(() => client.getStatus().phase === 'error');
  await waitFor(() => cleanupCount === 1);
  assert.equal(client.getStatus().audioSupported, false);
  assert.match(client.getStatus().error, /flags/u);
  assert.equal(client.getFrame(), null);
  const stopped = await client.stop();
  assert.equal(stopped.phase, 'idle');
  assert.equal(cleanupCount, 1, 'a later stop reuses the in-flight error cleanup');
});

test('validates frame metadata before retaining data and rejects unsafe sequences', async (t) => {
  const server = net.createServer((socket) => {
    let input = '';
    socket.on('data', (chunk) => {
      input += chunk.toString('utf8');
      if (!input.includes('\n')) return;
      socket.write(encodePacket(2, {
        sequence: Number.MAX_SAFE_INTEGER + 1,
        deviceId: 'usb:usb-phone-1',
        width: 4,
        height: 4,
        strides: [4, 2, 2],
        planeSizes: [16, 4, 4],
        fullRange: true,
      }, Buffer.alloc(24)));
    });
  });
  const port = await listen(server);
  t.after(() => close(server));
  const client = new UsbMirrorClient({
    request: async (method) => method === 'usb_mirror_start'
      ? { port, token: 'token', status: makeStatus() }
      : { phase: 'idle' },
  });

  await client.start({ udid: 'usb-phone-1' });
  await waitFor(() => client.getStatus().phase === 'error');
  assert.match(client.getStatus().error, /sequence/u);
  assert.equal(client.getFrame(), null);
});

test('rejects an oversized declared payload before waiting for or allocating its body', async (t) => {
  const server = net.createServer((socket) => {
    let input = '';
    socket.on('data', (chunk) => {
      input += chunk.toString('utf8');
      if (!input.includes('\n')) return;
      const header = Buffer.alloc(16);
      header.write('CMU1', 0, 4, 'ascii');
      header.writeUInt8(1, 4);
      header.writeUInt8(2, 5);
      header.writeUInt32LE(2, 8);
      header.writeUInt32LE(64 * 1024 * 1024 + 1, 12);
      socket.write(header);
    });
  });
  const port = await listen(server);
  t.after(() => close(server));
  const client = new UsbMirrorClient({
    request: async (method) => method === 'usb_mirror_start'
      ? { port, token: 'token', status: makeStatus() }
      : { phase: 'idle' },
  });
  t.after(async () => { await client.stop(); await close(server); });

  await client.start({ udid: 'usb-phone-1' });
  await waitFor(() => client.getStatus().phase === 'error');
  assert.match(client.getStatus().error, /exceeds 67108864 bytes/u);
  assert.equal(client.getFrame(), null);
});

test('cleans up a packet that stalls partway through its header', async (t) => {
  const originalSetTimeout = global.setTimeout;
  global.setTimeout = (callback, delay, ...args) => originalSetTimeout(callback, delay === 15_000 ? 5 : delay, ...args);
  t.after(() => { global.setTimeout = originalSetTimeout; });

  const server = net.createServer((socket) => {
    let input = '';
    socket.on('data', (chunk) => {
      input += chunk.toString('utf8');
      if (input.includes('\n')) socket.write(Buffer.from('CMU1'));
    });
  });
  const port = await listen(server);
  t.after(() => close(server));
  let stopCalls = 0;
  const client = new UsbMirrorClient({
    request: async (method) => {
      if (method === 'usb_mirror_start') return { port, token: 'token', status: makeStatus() };
      stopCalls += 1;
      return { phase: 'idle' };
    },
  });
  t.after(async () => { await client.stop(); await close(server); });

  await client.start({ udid: 'usb-phone-1' });
  await waitFor(() => client.getStatus().phase === 'error');
  await waitFor(() => stopCalls === 1);
  assert.match(client.getStatus().error, /Timed out while receiving/u);
  assert.equal(client.getFrame(), null);
});

test('peer close reports a local stopped error and releases only the USB video lease', async (t) => {
  const server = net.createServer((socket) => {
    socket.on('error', () => {});
    let input = '';
    socket.on('data', (chunk) => {
      input += chunk.toString('utf8');
      if (!input.includes('\n')) return;
      socket.end(encodePacket(1, { ...makeStatus(), phase: 'waiting' }));
    });
  });
  const port = await listen(server);
  t.after(() => close(server));
  const calls = [];
  const client = new UsbMirrorClient({
    request: async (method) => {
      calls.push(method);
      if (method === 'usb_mirror_start') return { port, token: 'token', status: makeStatus() };
      return { phase: 'idle', running: false };
    },
  });
  t.after(async () => { await client.stop(); await close(server); });

  await client.start({ udid: 'usb-phone-1' });
  await waitFor(() => client.getStatus().phase === 'error');
  await waitFor(() => calls.includes('usb_mirror_stop'));
  assert.equal(client.getStatus().running, false);
  assert.match(client.getStatus().error, /closed the stream|disconnected unexpectedly/u);
  assert.equal(calls.filter((method) => method === 'usb_mirror_stop').length, 1);
});

test('rejects I420 planes whose stride cannot contain a full row', async (t) => {
  const server = net.createServer((socket) => {
    let input = '';
    socket.on('data', (chunk) => {
      input += chunk.toString('utf8');
      if (input.includes('\n')) socket.write(videoPacket(1, { strides: [3, 2, 2] }));
    });
  });
  const port = await listen(server);
  t.after(() => close(server));
  const client = new UsbMirrorClient({
    request: async (method) => method === 'usb_mirror_start'
      ? { port, token: 'token', status: makeStatus() }
      : { phase: 'idle' },
  });
  t.after(async () => { await client.stop(); await close(server); });

  await client.start({ udid: 'usb-phone-1' });
  await waitFor(() => client.getStatus().phase === 'error');
  assert.match(client.getStatus().error, /strides\[0\]/u);
  assert.equal(client.getFrame(), null);
});
