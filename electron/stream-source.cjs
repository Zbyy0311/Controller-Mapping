'use strict';

const { EventEmitter } = require('node:events');
const crypto = require('node:crypto');
const http = require('node:http');

const MAX_CLIENTS = 4;
const MAX_FPS = 60;
const FRAME_INTERVAL_MS = Math.floor(1000 / MAX_FPS);
const FRAME_STALE_MS = 1_500;
const STATUS_EMIT_INTERVAL_MS = 100;
const MAX_DIMENSION = 8192;
const MAX_FRAME_BYTES = 64 * 1024 * 1024;
const HEADER_BYTES = 48;
const STREAM_MAGIC = Buffer.from('I420');
const STREAM_VERSION = 1;
const PACKET_BLACK = 0;
const PACKET_VIDEO = 1;

// Packet layout (little endian): 0..3 "I420", 4 version, 5 kind (0 black,
// 1 video), 6..7 flags, 8..15 Float64 sequence, 16..19 width, 20..23 height,
// 24..35 Y/U/V strides, 36..47 Y/U/V plane byte sizes, then the three planes.
// Video payloads retain the source strides and plane padding verbatim.
function makeBlackPacket(sequence = 0) {
  const packet = Buffer.alloc(HEADER_BYTES);
  STREAM_MAGIC.copy(packet, 0);
  packet.writeUInt8(STREAM_VERSION, 4);
  packet.writeUInt8(PACKET_BLACK, 5);
  packet.writeUInt16LE(0, 6);
  packet.writeDoubleLE(Number.isSafeInteger(sequence) && sequence >= 0 ? sequence : 0, 8);
  return packet;
}

function makeVideoPacket(frame) {
  if (!frame || !Number.isSafeInteger(frame.sequence) || frame.sequence < 0) {
    throw new TypeError('Mirror frame sequence is invalid.');
  }
  const { width, height, strides, planeSizes, data } = frame;
  if (!Number.isInteger(width) || !Number.isInteger(height) || width < 1 || height < 1 || width > MAX_DIMENSION || height > MAX_DIMENSION) {
    throw new TypeError('Mirror frame dimensions are invalid.');
  }
  if (!Array.isArray(strides) || strides.length !== 3 || !Array.isArray(planeSizes) || planeSizes.length !== 3) {
    throw new TypeError('Mirror frame plane metadata is invalid.');
  }
  const payload = Buffer.isBuffer(data)
    ? data
    : data instanceof Uint8Array
      ? Buffer.from(data.buffer, data.byteOffset, data.byteLength)
      : null;
  if (!payload) throw new TypeError('Mirror frame payload is invalid.');

  const chromaWidth = Math.ceil(width / 2);
  const chromaHeight = Math.ceil(height / 2);
  const rowBytes = [width, chromaWidth, chromaWidth];
  const rowCounts = [height, chromaHeight, chromaHeight];
  let payloadBytes = 0;
  for (let plane = 0; plane < 3; plane += 1) {
    if (!Number.isInteger(strides[plane]) || strides[plane] < rowBytes[plane] || strides[plane] > 0xffffffff
      || !Number.isInteger(planeSizes[plane]) || planeSizes[plane] > MAX_FRAME_BYTES
      || planeSizes[plane] < strides[plane] * rowCounts[plane]) {
      throw new TypeError(`Mirror frame plane ${plane} is outside its declared bounds.`);
    }
    payloadBytes += planeSizes[plane];
  }
  if (payloadBytes > MAX_FRAME_BYTES || payloadBytes > payload.byteLength) {
    throw new TypeError('Mirror frame payload is outside its declared bounds.');
  }

  const packet = Buffer.allocUnsafe(HEADER_BYTES + payloadBytes);
  STREAM_MAGIC.copy(packet, 0);
  packet.writeUInt8(STREAM_VERSION, 4);
  packet.writeUInt8(PACKET_VIDEO, 5);
  packet.writeUInt16LE(1, 6); // I420 uses full-range BT.709 coefficients in the viewer.
  packet.writeDoubleLE(frame.sequence, 8);
  packet.writeUInt32LE(width, 16);
  packet.writeUInt32LE(height, 20);
  strides.forEach((value, index) => packet.writeUInt32LE(value, 24 + index * 4));
  planeSizes.forEach((value, index) => packet.writeUInt32LE(value, 36 + index * 4));
  payload.copy(packet, HEADER_BYTES, 0, payloadBytes);
  return packet;
}

function isLoopbackAddress(address) {
  return address === '127.0.0.1' || address === '::1' || address === '::ffff:127.0.0.1';
}

function parseLocalHost(value, port) {
  if (typeof value !== 'string' || value.length > 255) return false;
  let parsed;
  try { parsed = new URL(`http://${value}`); } catch { return false; }
  return !parsed.username && !parsed.password && !parsed.search && !parsed.hash
    && parsed.pathname === '/' && ['127.0.0.1', 'localhost'].includes(parsed.hostname.toLowerCase())
    && parsed.port === String(port);
}

function isLocalOrigin(value, port) {
  if (value === undefined) return true;
  if (typeof value !== 'string' || value.length > 512) return false;
  let parsed;
  try { parsed = new URL(value); } catch { return false; }
  return parsed.protocol === 'http:' && !parsed.username && !parsed.password
    && parsed.pathname === '/' && !parsed.search && !parsed.hash
    && ['127.0.0.1', 'localhost'].includes(parsed.hostname.toLowerCase())
    && parsed.port === String(port);
}

class LocalStreamSource extends EventEmitter {
  constructor({ mirrorClient } = {}) {
    super();
    if (!mirrorClient || typeof mirrorClient.getStatus !== 'function' || typeof mirrorClient.getFrame !== 'function') {
      throw new TypeError('LocalStreamSource requires a mirrorClient with getStatus() and getFrame().');
    }

    this.mirrorClient = mirrorClient;
    this._generation = 0;
    this._startPromise = null;
    this._stopPromise = null;
    this._shutdownPromise = null;
    this._httpServer = null;
    this._wsServer = null;
    this._port = null;
    this._token = null;
    this._url = null;
    this._running = false;
    this._timer = null;
    this._statusTimer = null;
    this._lastStatusAt = 0;
    this._lastStatusSignature = null;
    this._clients = new Set();
    this._connections = new Set();
    this._error = null;
    this._selectedDeviceId = null;
    this._lastSequence = 0;
    this._latestPacket = null;
    this._latestFrameAt = 0;
    this._latestWidth = 0;
    this._latestHeight = 0;
    this._videoVisible = false;
    this._frameTimes = [];
  }

  start() {
    if (this._running) return Promise.resolve(this.getStatus());
    if (this._startPromise) return this._startPromise;
    if (this._stopPromise) return this._stopPromise.then(() => this.start());

    const generation = ++this._generation;
    this._error = null;
    this._url = null;
    this._port = null;
    this._token = crypto.randomBytes(32).toString('hex');
    this._selectedDeviceId = null;
    this._lastSequence = 0;
    this._latestPacket = null;
    this._latestFrameAt = 0;
    this._latestWidth = 0;
    this._latestHeight = 0;
    this._videoVisible = false;
    this._frameTimes = [];
    this._publishStatus(true);

    this._startPromise = this._start(generation)
      .catch(async (error) => {
        if (generation === this._generation) this._setError(error);
        await this._shutdown();
        return this.getStatus();
      })
      .finally(() => { this._startPromise = null; });
    return this._startPromise;
  }

  async _start(generation) {
    const { WebSocketServer } = require('ws');
    const httpServer = http.createServer((request, response) => this._handleRequest(request, response));
    const wsServer = new WebSocketServer({ noServer: true, maxPayload: 1024, perMessageDeflate: false });
    this._httpServer = httpServer;
    this._wsServer = wsServer;

    httpServer.on('connection', (socket) => {
      this._connections.add(socket);
      socket.once('close', () => this._connections.delete(socket));
    });
    httpServer.on('error', (error) => {
      if (this._running) this._setError(error);
    });
    httpServer.on('upgrade', (request, socket, head) => this._handleUpgrade(request, socket, head));
    wsServer.on('connection', (socket) => this._handleClient(socket));
    wsServer.on('error', (error) => {
      if (this._running) this._setError(error);
    });

    await new Promise((resolve, reject) => {
      const onError = (error) => {
        httpServer.off('listening', onListening);
        reject(error);
      };
      const onListening = () => {
        httpServer.off('error', onError);
        resolve();
      };
      httpServer.once('error', onError);
      httpServer.once('listening', onListening);
      httpServer.listen({ host: '127.0.0.1', port: 0, exclusive: true });
    });

    if (generation !== this._generation || this._stopPromise) {
      await this._closeLateStart(httpServer, wsServer);
      return this.getStatus();
    }
    const address = httpServer.address();
    this._port = address.port;
    this._url = `http://127.0.0.1:${this._port}/${this._token}/`;
    this._running = true;
    this._timer = setInterval(() => this._tick(), FRAME_INTERVAL_MS);
    if (typeof this._timer.unref === 'function') this._timer.unref();
    this._tick();
    this._publishStatus(true);
    return this.getStatus();
  }

  stop() {
    if (this._stopPromise) return this._stopPromise;
    this._generation += 1;
    this._running = false;
    if (this._timer) clearInterval(this._timer);
    this._timer = null;
    if (this._statusTimer) clearTimeout(this._statusTimer);
    this._statusTimer = null;
    this._url = null;
    this._port = null;
    this._token = null;
    this._latestPacket = null;
    this._videoVisible = false;
    this._frameTimes = [];
    this._stopPromise = this._stopInternal().finally(() => {
      this._stopPromise = null;
      this._publishStatus(true);
    });
    this._publishStatus(true);
    return this._stopPromise;
  }

  async _stopInternal() {
    const startPromise = this._startPromise;
    if (startPromise) {
      let timer;
      await Promise.race([
        startPromise.catch(() => {}),
        new Promise((resolve) => { timer = setTimeout(resolve, 200); }),
      ]);
      clearTimeout(timer);
    }
    await this._shutdown();
    return this.getStatus();
  }

  async _closeLateStart(httpServer, wsServer) {
    for (const client of wsServer.clients) {
      try { client.terminate(); } catch { /* A pending start has no expected peers. */ }
    }
    const closes = [];
    closes.push(new Promise((resolve) => {
      try { wsServer.close(() => resolve()); } catch { resolve(); }
    }));
    if (httpServer.listening) {
      closes.push(new Promise((resolve) => {
        try { httpServer.close(() => resolve()); } catch { resolve(); }
        if (typeof httpServer.closeAllConnections === 'function') httpServer.closeAllConnections();
      }));
    }
    let timer;
    await Promise.race([
      Promise.all(closes),
      new Promise((resolve) => { timer = setTimeout(resolve, 250); }),
    ]);
    clearTimeout(timer);
    if (typeof httpServer.closeAllConnections === 'function') httpServer.closeAllConnections();
  }

  async _shutdown() {
    if (this._shutdownPromise) return this._shutdownPromise;
    const httpServer = this._httpServer;
    const wsServer = this._wsServer;
    if (!httpServer && !wsServer) return;

    this._shutdownPromise = (async () => {
      for (const client of this._clients) {
        try { client.terminate(); } catch { /* A closing peer is already gone. */ }
      }
      this._clients.clear();
      for (const socket of this._connections) {
        try { socket.destroy(); } catch { /* Ignore sockets that closed concurrently. */ }
      }
      this._connections.clear();

      const closes = [];
      if (wsServer) closes.push(new Promise((resolve) => {
        try { wsServer.close(() => resolve()); } catch { resolve(); }
      }));
      if (httpServer) closes.push(new Promise((resolve) => {
        if (!httpServer.listening) return resolve();
        try { httpServer.close(() => resolve()); } catch { resolve(); }
        if (typeof httpServer.closeAllConnections === 'function') httpServer.closeAllConnections();
      }));

      let deadline;
      await Promise.race([
        Promise.all(closes),
        new Promise((resolve) => { deadline = setTimeout(resolve, 1_500); }),
      ]);
      clearTimeout(deadline);
      for (const socket of this._connections) {
        try { socket.destroy(); } catch { /* Bounded shutdown fallback. */ }
      }
      this._connections.clear();
      if (this._httpServer === httpServer) this._httpServer = null;
      if (this._wsServer === wsServer) this._wsServer = null;
      this._port = null;
      this._running = false;
    })().finally(() => { this._shutdownPromise = null; });
    return this._shutdownPromise;
  }

  getStatus() {
    let mirrorStatus = {};
    try { mirrorStatus = this.mirrorClient.getStatus() || {}; } catch { /* Keep the local source status available. */ }
    const now = Date.now();
    this._frameTimes = this._frameTimes.filter((time) => now - time <= 1_000);
    const status = {
      running: this._running,
      url: this._running ? this._url : null,
      clients: this._clients.size,
      fps: this._frameTimes.length,
      width: this._latestWidth || (Number.isInteger(mirrorStatus.width) ? mirrorStatus.width : 0),
      height: this._latestHeight || (Number.isInteger(mirrorStatus.height) ? mirrorStatus.height : 0),
      message: this._error
        ? this._error
        : this._running
          ? (this._videoVisible ? '正在向 OBS 提供镜像画面' : (mirrorStatus.message || '等待镜像画面'))
          : 'OBS 画面源未启动',
    };
    if (this._error) status.error = this._error;
    else if (typeof mirrorStatus.error === 'string' && mirrorStatus.error) status.error = mirrorStatus.error;
    return status;
  }

  _handleRequest(request, response) {
    const port = this._port;
    const securityHeaders = {
      'Cache-Control': 'no-store, no-cache, must-revalidate',
      'Pragma': 'no-cache',
      'X-Content-Type-Options': 'nosniff',
      'Referrer-Policy': 'no-referrer',
      'X-Frame-Options': 'DENY',
      'Content-Security-Policy': this._contentSecurityPolicy(port),
    };
    const respond = (code, body = '') => {
      const content = Buffer.from(body);
      response.writeHead(code, {
        ...securityHeaders,
        'Content-Type': 'text/html; charset=utf-8',
        'Content-Length': content.length,
      });
      response.end(content);
    };

    if (!port || !parseLocalHost(request.headers.host, port) || !isLocalOrigin(request.headers.origin, port)) {
      respond(403, 'Forbidden');
      return;
    }
    let parsed;
    try { parsed = new URL(request.url, `http://127.0.0.1:${port}`); } catch {
      respond(400, 'Bad Request');
      return;
    }
    if (request.method !== 'GET') {
      response.writeHead(405, { ...securityHeaders, Allow: 'GET', 'Content-Length': '0' });
      response.end();
      return;
    }
    if (parsed.pathname !== `/${this._token}/` || parsed.search || parsed.hash) {
      respond(404, 'Not Found');
      return;
    }
    const html = require('node:fs').readFileSync(require('node:path').join(__dirname, 'stream-viewer.html'));
    response.writeHead(200, {
      ...securityHeaders,
      'Content-Type': 'text/html; charset=utf-8',
      'Content-Length': html.length,
    });
    response.end(html);
  }

  _contentSecurityPolicy(port) {
    let html = '';
    try { html = require('node:fs').readFileSync(require('node:path').join(__dirname, 'stream-viewer.html'), 'utf8'); } catch { /* A missing viewer remains blocked by the source directives. */ }
    const inlineHash = (tag) => {
      const match = html.match(new RegExp(`<${tag}>([\\s\\S]*?)<\\/${tag}>`, 'u'));
      if (!match) return "'none'";
      // HTML parsers normalize CRLF/CR before validating inline CSP hashes.
      // Windows-packaged source files may retain CRLF bytes on disk.
      const digest = crypto.createHash('sha256').update(match[1].replace(/\r\n?/gu, '\n'), 'utf8').digest('base64');
      return `'sha256-${digest}'`;
    };
    return `default-src 'none'; script-src ${inlineHash('script')}; style-src ${inlineHash('style')}; connect-src ws://127.0.0.1:${port} ws://localhost:${port}; img-src 'none'; media-src 'none'; object-src 'none'; base-uri 'none'; form-action 'none'; frame-ancestors 'none'`;
  }

  _handleUpgrade(request, socket, head) {
    const port = this._port;
    let parsed;
    try { parsed = new URL(request.url, `http://127.0.0.1:${port || 0}`); } catch { socket.destroy(); return; }
    if (!this._running || !port || !isLoopbackAddress(request.socket.remoteAddress)
      || !parseLocalHost(request.headers.host, port)
      || !isLocalOrigin(request.headers.origin, port)
      || parsed.pathname !== `/${this._token}/ws` || parsed.search || parsed.hash
      || this._clients.size >= MAX_CLIENTS) {
      socket.destroy();
      return;
    }
    this._wsServer.handleUpgrade(request, socket, head, (client) => {
      this._wsServer.emit('connection', client, request);
    });
  }

  _handleClient(client) {
    this._clients.add(client);
    client.on('error', () => { /* Client disconnects are reflected by close/status, not EventEmitter error. */ });
    client.on('close', () => {
      this._clients.delete(client);
      this._publishStatus();
    });
    client.on('message', () => {
      try { client.close(1008, 'Read-only video source'); } catch { client.terminate(); }
    });
    const now = Date.now();
    if (this._latestPacket && now - this._latestFrameAt <= FRAME_STALE_MS) {
      this._sendPacket(client, this._latestPacket);
    } else {
      this._sendPacket(client, makeBlackPacket(this._lastSequence));
    }
    this._publishStatus();
  }

  _sendPacket(client, packet) {
    const { WebSocket } = require('ws');
    if (client.readyState !== WebSocket.OPEN) return false;
    // A peer may hold roughly one frame in its socket buffer; skip newer frames
    // while that frame is pending instead of queuing an ever-growing backlog.
    if (packet.length > 0 && client.bufferedAmount >= packet.length) return false;
    try {
      client.send(packet, { binary: true, compress: false }, (error) => {
        if (error && client.readyState === WebSocket.OPEN) {
          try { client.close(1011, 'Stream send failed'); } catch { client.terminate(); }
        }
      });
      return true;
    } catch {
      try { client.terminate(); } catch { /* The peer has already closed. */ }
      return false;
    }
  }

  _tick() {
    if (!this._running) return;
    const now = Date.now();
    let mirrorStatus;
    try {
      mirrorStatus = this.mirrorClient.getStatus() || {};
      if (this._error) this._setError(null);
    } catch (error) {
      this._setError(error);
      this._clearStaleVideo(now);
      return;
    }

    const selectedDeviceId = typeof mirrorStatus.selectedDeviceId === 'string' && mirrorStatus.selectedDeviceId
      ? mirrorStatus.selectedDeviceId
      : null;
    if (selectedDeviceId !== this._selectedDeviceId) {
      this._selectedDeviceId = selectedDeviceId;
      this._lastSequence = 0;
      this._latestPacket = null;
      this._latestFrameAt = 0;
      this._latestWidth = 0;
      this._latestHeight = 0;
      this._frameTimes = [];
      if (this._videoVisible) this._broadcast(makeBlackPacket());
      this._videoVisible = false;
    }

    let frame = null;
    if (selectedDeviceId) {
      try { frame = this.mirrorClient.getFrame(this._lastSequence, selectedDeviceId); } catch (error) {
        this._setError(error);
      }
    }
    if (frame && Number.isFinite(frame.receivedAt) && now - frame.receivedAt > FRAME_STALE_MS) {
      this._lastSequence = frame.sequence;
      frame = null;
    }
    if (frame && frame.sequence > this._lastSequence) {
      try {
        const packet = makeVideoPacket(frame);
        this._lastSequence = frame.sequence;
        this._latestPacket = packet;
        this._latestFrameAt = Number.isFinite(frame.receivedAt) ? frame.receivedAt : now;
        this._latestWidth = frame.width;
        this._latestHeight = frame.height;
        this._videoVisible = true;
        this._frameTimes.push(now);
        this._frameTimes = this._frameTimes.filter((time) => now - time <= 1_000);
        this._broadcast(packet);
        this._publishStatus();
      } catch (error) {
        this._setError(error);
      }
      return;
    }

    if (this._clearStaleVideo(now)) return;
    this._publishStatus();
  }

  _clearStaleVideo(now) {
    if (this._videoVisible && now - this._latestFrameAt > FRAME_STALE_MS) {
      this._latestPacket = null;
      this._videoVisible = false;
      this._frameTimes = [];
      this._broadcast(makeBlackPacket(this._lastSequence));
      this._publishStatus();
      return true;
    }
    return false;
  }

  _broadcast(packet) {
    for (const client of this._clients) this._sendPacket(client, packet);
  }

  _setError(error) {
    const message = error ? (error instanceof Error ? error.message : String(error)) : null;
    if (this._error === message) return;
    this._error = message;
    this._publishStatus(true);
  }

  _publishStatus(force = false) {
    const status = this.getStatus();
    const signature = JSON.stringify(status);
    if (!force && signature === this._lastStatusSignature) return;
    const waitMs = force ? 0 : Math.max(0, STATUS_EMIT_INTERVAL_MS - (Date.now() - this._lastStatusAt));
    if (waitMs > 0) {
      if (!this._statusTimer) {
        this._statusTimer = setTimeout(() => {
          this._statusTimer = null;
          this._publishStatus(true);
        }, waitMs);
        if (typeof this._statusTimer.unref === 'function') this._statusTimer.unref();
      }
      return;
    }
    if (this._statusTimer) clearTimeout(this._statusTimer);
    this._statusTimer = null;
    this._lastStatusSignature = signature;
    this._lastStatusAt = Date.now();
    try { this.emit('status', status); } catch { /* A status observer must not break the local stream. */ }
  }
}

module.exports = {
  LocalStreamSource,
  STREAM_HEADER_BYTES: HEADER_BYTES,
  STREAM_PACKET_BLACK: PACKET_BLACK,
  STREAM_PACKET_VIDEO: PACKET_VIDEO,
  makeBlackPacket,
  makeVideoPacket,
};
