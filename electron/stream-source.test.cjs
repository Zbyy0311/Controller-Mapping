'use strict';

const test = require('node:test');
const assert = require('node:assert/strict');
const http = require('node:http');
const WebSocket = require('ws');
const {
  LocalStreamSource,
  STREAM_HEADER_BYTES,
  STREAM_PACKET_BLACK,
  STREAM_PACKET_VIDEO,
  makeVideoPacket,
} = require('./stream-source.cjs');

class FakeMirrorClient {
  constructor(frame = null) {
    this.frame = frame;
    this.selectedDeviceId = frame ? frame.deviceId : 'device-1';
    this.sequence = frame?.sequence ?? 0;
    this.status = { phase: 'waiting', message: '等待测试镜像帧', width: 0, height: 0 };
  }

  getStatus() {
    return { ...this.status, selectedDeviceId: this.selectedDeviceId };
  }

  getFrame(afterSequence, deviceId) {
    if (!this.frame || deviceId !== this.selectedDeviceId || this.frame.sequence <= afterSequence) return null;
    return this.frame;
  }

  pushFrame(frame) {
    this.frame = frame;
    this.sequence = frame.sequence;
  }

  clearFrame() {
    this.frame = null;
  }
}

function smallFrame(sequence = 1, receivedAt = Date.now()) {
  return {
    sequence,
    deviceId: 'device-1',
    width: 3,
    height: 3,
    strides: [4, 3, 3],
    planeSizes: [12, 6, 6],
    data: Buffer.from([
      16, 32, 48, 0, 64, 80, 96, 0, 112, 128, 144, 0,
      128, 128, 128, 128, 0, 0,
      128, 128, 128, 128, 0, 0,
    ]),
    receivedAt,
  };
}

function largeFrame(sequence, receivedAt = Date.now()) {
  const width = 256;
  const height = 256;
  const ySize = width * height;
  const chromaSize = (width / 2) * (height / 2);
  return {
    sequence,
    deviceId: 'device-1',
    width,
    height,
    strides: [width, width / 2, width / 2],
    planeSizes: [ySize, chromaSize, chromaSize],
    data: Buffer.alloc(ySize + chromaSize * 2, 128),
    receivedAt,
  };
}

async function createSource(t, mirrorClient) {
  const source = new LocalStreamSource({ mirrorClient });
  t.after(async () => { await source.stop(); });
  const status = await source.start();
  assert.equal(status.running, true, status.error || status.message);
  return { source, status };
}

async function connect(url) {
  const client = new WebSocket(url);
  const packets = [];
  client.on('message', (data) => packets.push(Buffer.from(data)));
  await new Promise((resolve, reject) => {
    client.once('open', resolve);
    client.once('error', reject);
  });
  return {
    client,
    packets,
    async nextPacket(predicate, timeoutMs = 700) {
      const existing = packets.find(predicate);
      if (existing) return existing;
      return new Promise((resolve, reject) => {
        const timer = setTimeout(() => {
          cleanup();
          reject(new Error('Timed out waiting for stream packet.'));
        }, timeoutMs);
        const onMessage = (data) => {
          const packet = Buffer.from(data);
          packets.push(packet);
          if (!predicate(packet)) return;
          cleanup();
          resolve(packet);
        };
        const cleanup = () => {
          clearTimeout(timer);
          client.off('message', onMessage);
        };
        client.on('message', onMessage);
      });
    },
  };
}

function packetKind(packet) {
  return packet.length >= STREAM_HEADER_BYTES ? packet.readUInt8(5) : -1;
}

function sleep(ms) {
  return new Promise((resolve) => setTimeout(resolve, ms));
}

function requestWithHost(url, host) {
  const parsed = new URL(url);
  return new Promise((resolve, reject) => {
    const request = http.request({
      hostname: parsed.hostname,
      port: parsed.port,
      path: `${parsed.pathname}${parsed.search}`,
      headers: { Host: host },
    }, (response) => {
      response.resume();
      response.once('end', () => resolve(response.statusCode));
    });
    request.once('error', reject);
    request.end();
  });
}

test('serves a token page only on loopback and stops/restarts cleanly', async (t) => {
  const { source, status } = await createSource(t, new FakeMirrorClient());
  const parsed = new URL(status.url);
  assert.equal(parsed.hostname, '127.0.0.1');
  assert.notEqual(parsed.port, '');
  assert.match(parsed.pathname, /^\/[a-f0-9]{64}\/$/u);

  const noToken = await fetch(`${parsed.origin}/`);
  assert.equal(noToken.status, 404);
  const externalOrigin = await fetch(status.url, { headers: { Origin: 'http://untrusted.example' } });
  assert.equal(externalOrigin.status, 403);
  assert.equal(await requestWithHost(status.url, 'untrusted.example'), 403);

  const page = await fetch(status.url);
  assert.equal(page.status, 200);
  assert.match(page.headers.get('content-security-policy'), /default-src 'none'/u);
  assert.equal(page.headers.get('cache-control'), 'no-store, no-cache, must-revalidate');
  assert.equal(page.headers.get('access-control-allow-origin'), null);
  const html = await page.text();
  for (const tag of ['script', 'style']) {
    const body = html.match(new RegExp(`<${tag}>([\\s\\S]*?)<\\/${tag}>`, 'u'))[1].replace(/\r\n?/gu, '\n');
    const hash = require('node:crypto').createHash('sha256').update(body).digest('base64');
    assert.ok(page.headers.get('content-security-policy').includes(`'sha256-${hash}'`), `${tag} CSP hash must match the browser-normalized content`);
  }
  assert.match(html, /margin: 0/u);
  assert.match(html, /getContext\('webgl'/u);
  assert.doesNotMatch(html, /<button\b|<video\b|status-overlay/iu);

  const firstToken = parsed.pathname;
  await source.stop();
  assert.equal(source.getStatus().running, false);
  assert.equal(source.getStatus().url, null);

  const restarted = await source.start();
  assert.equal(restarted.running, true);
  assert.notEqual(new URL(restarted.url).pathname, firstToken);
});

test('streams padded odd-sized I420 and notifies clients to clear after a stale frame', async (t) => {
  const mirror = new FakeMirrorClient(smallFrame());
  const { source, status } = await createSource(t, mirror);
  const receivedStatuses = [];
  source.on('status', (value) => receivedStatuses.push(value));
  const stream = await connect(status.url.replace(/^http:/u, 'ws:').replace(/\/$/u, '/ws'));
  t.after(() => stream.client.terminate());

  const video = await stream.nextPacket((packet) => packetKind(packet) === STREAM_PACKET_VIDEO);
  assert.equal(video.readUInt32LE(16), 3);
  assert.equal(video.readUInt32LE(20), 3);
  assert.deepEqual([24, 28, 32].map((offset) => video.readUInt32LE(offset)), [4, 3, 3]);
  assert.deepEqual([36, 40, 44].map((offset) => video.readUInt32LE(offset)), [12, 6, 6]);
  assert.deepEqual([...video.subarray(STREAM_HEADER_BYTES)], [...smallFrame().data]);
  assert.equal(source.getStatus().clients, 1);
  await sleep(120);
  assert.ok(receivedStatuses.some((value) => value.clients === 1));

  mirror.clearFrame();
  const black = await stream.nextPacket((packet) => packetKind(packet) === STREAM_PACKET_BLACK, 1_900);
  assert.equal(black.length, STREAM_HEADER_BYTES);
  assert.equal(source.getStatus().fps, 0);
});

test('skips frames while a loopback WebSocket has approximately one frame queued', async (t) => {
  const mirror = new FakeMirrorClient();
  const { source, status } = await createSource(t, mirror);
  const stream = await connect(status.url.replace(/^http:/u, 'ws:').replace(/\/$/u, '/ws'));
  t.after(() => stream.client.terminate());
  await stream.nextPacket((packet) => packetKind(packet) === STREAM_PACKET_BLACK);
  await sleep(25);

  const peer = [...source._wsServer.clients][0];
  assert.ok(peer);
  const approximateFrameBytes = largeFrame(1).data.length + STREAM_HEADER_BYTES;
  let queuedBytes = approximateFrameBytes;
  let videoSendCount = 0;
  Object.defineProperty(peer, 'bufferedAmount', { configurable: true, get: () => queuedBytes });
  const originalSend = peer.send;
  peer.send = function sendWithCounter(data, options, callback) {
    if (Buffer.byteLength(data) > STREAM_HEADER_BYTES) videoSendCount += 1;
    return originalSend.call(this, data, options, callback);
  };

  mirror.pushFrame(largeFrame(1));
  await sleep(90);
  assert.equal(videoSendCount, 0, 'a peer with one frame queued should not receive additional video');

  queuedBytes = 0;
  mirror.pushFrame(largeFrame(2));
  const video = await stream.nextPacket((packet) => packetKind(packet) === STREAM_PACKET_VIDEO);
  assert.equal(packetKind(video), STREAM_PACKET_VIDEO);
  assert.equal(videoSendCount, 1);
  assert.ok(queuedBytes <= approximateFrameBytes, `the configured pending queue should stay at one ${approximateFrameBytes}-byte frame`);
});

test('clears an old frame even when the mirror status reader throws', async (t) => {
  const mirror = new FakeMirrorClient(smallFrame());
  const { source, status } = await createSource(t, mirror);
  const stream = await connect(status.url.replace(/^http:/u, 'ws:').replace(/\/$/u, '/ws'));
  t.after(() => stream.client.terminate());
  await stream.nextPacket(packet => packetKind(packet) === STREAM_PACKET_VIDEO);
  source._latestFrameAt = Date.now() - 2_000;
  mirror.getStatus = () => { throw new Error('receiver unavailable'); };
  const black = await stream.nextPacket(packet => packetKind(packet) === STREAM_PACKET_BLACK);
  assert.equal(black.length, STREAM_HEADER_BYTES);
  assert.equal(source.getStatus().fps, 0);
  assert.match(source.getStatus().error, /receiver unavailable/u);
});

test('bounds the 48-byte binary header payload before allocation', () => {
  assert.throws(() => makeVideoPacket({
    ...smallFrame(),
    planeSizes: [12, 3, 6],
  }), /plane 1/u);
  assert.throws(() => makeVideoPacket({
    ...smallFrame(),
    strides: [0xffffffff, 3, 3],
    planeSizes: [12, 6, 6],
  }), /plane 0/u);
  const black = require('./stream-source.cjs').makeBlackPacket(7);
  assert.equal(black.length, STREAM_HEADER_BYTES);
  assert.equal(packetKind(black), STREAM_PACKET_BLACK);
  assert.equal(black.readDoubleLE(8), 7);
});

test('stop cancels a pending start without leaving a listener or timer running', async () => {
  const source = new LocalStreamSource({ mirrorClient: new FakeMirrorClient() });
  const starting = source.start();
  const stopping = source.stop();
  const [started] = await Promise.all([starting, stopping]);
  assert.equal(started.running, false);
  assert.equal(source.getStatus().running, false);
  assert.equal(source._httpServer, null);
  assert.equal(source._wsServer, null);
});
