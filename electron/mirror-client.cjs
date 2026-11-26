'use strict';

const { EventEmitter } = require('node:events');
const childProcess = require('node:child_process');
const crypto = require('node:crypto');
const net = require('node:net');
const os = require('node:os');
const path = require('node:path');
const {
  MessageType,
  MirrorProtocolParser,
} = require('./mirror-protocol.cjs');

const READY_TIMEOUT_MS = 15_000;
const STOP_TIMEOUT_MS = 4_000;
const STATUS_INTERVAL_MS = 500;
const FRAME_FRESHNESS_MS = 1_500;
const AUDIO_RETENTION_MS = 250;
const AUDIO_MAX_CHUNKS = 128;
const AUDIO_MAX_BYTES = 2 * 1024 * 1024;
const MAX_DEVICES = 4;
const DEFAULT_NAME = 'Controller Mapping';
const HOST_EXE = 'iPhoneMirror.WirelessHost.exe';

class MirrorClientError extends Error {
  constructor(message, code = 'MIRROR_CLIENT_ERROR') {
    super(message);
    this.name = 'MirrorClientError';
    this.code = code;
  }
}

function createPipePath() {
  const token = crypto.randomUUID().replaceAll('-', '');
  if (process.platform === 'win32') return `\\\\.\\pipe\\ControllerMapping-AirPlay-${token}`;
  return path.join(os.tmpdir(), `ControllerMapping-AirPlay-${process.pid}-${token}.sock`);
}

function createStopEventName() {
  return `Local\\ControllerMapping-AirPlay-${crypto.randomUUID().replaceAll('-', '')}`;
}

function validateStartOptions(options) {
  if (!options || typeof options !== 'object' || Array.isArray(options)) {
    throw new TypeError('MirrorClient.start options must be an object.');
  }
  const quality = options.quality === undefined ? 'sharp' : options.quality;
  if (quality !== 'balanced' && quality !== 'sharp') {
    throw new TypeError("quality must be either 'balanced' or 'sharp'.");
  }
  const name = options.name === undefined ? DEFAULT_NAME : options.name;
  if (typeof name !== 'string' || !name.trim() || name.length > 128 || /[\u0000-\u001f\u007f]/u.test(name)) {
    throw new TypeError('name must be a non-empty string of at most 128 characters without control characters.');
  }
  return {
    quality,
    name: name.trim(),
    width: quality === 'sharp' ? 1920 : 1280,
    height: quality === 'sharp' ? 1080 : 720,
    fps: quality === 'sharp' ? 60 : 30,
  };
}

function waitForExit(promise, timeoutMs) {
  if (timeoutMs <= 0) return Promise.resolve(false);
  let timer;
  return Promise.race([
    promise.then(() => true),
    new Promise((resolve) => { timer = setTimeout(() => resolve(false), timeoutMs); }),
  ]).finally(() => clearTimeout(timer));
}

class MirrorClient extends EventEmitter {
  constructor({ runtimeDir, log } = {}) {
    super();
    if (typeof runtimeDir !== 'string' || !runtimeDir.trim()) {
      throw new TypeError('MirrorClient requires runtimeDir pointing to the copied WirelessHost runtime.');
    }
    if (log !== undefined && typeof log !== 'function') {
      throw new TypeError('log must be a function when supplied.');
    }

    this.runtimeDir = path.resolve(runtimeDir);
    this.logCallback = log;
    this._phase = 'idle';
    this._quality = 'sharp';
    this._receiverName = DEFAULT_NAME;
    this._width = 1920;
    this._height = 1080;
    this._fps = 0;
    this._lastError = null;
    this._readyReceived = false;
    this._readyTimer = null;
    this._heartbeatTimer = null;
    this._statusTimer = null;
    this._lastStatusAt = 0;
    this._lastStatusSignature = null;
    this._pendingReady = null;
    this._server = null;
    this._socket = null;
    this._parser = null;
    this._child = null;
    this._childExited = true;
    this._childExitPromise = null;
    this._resolveChildExit = null;
    this._tearingDown = false;
    this._stopPromise = null;
    this._restartPromise = null;
    this._terminationPromise = null;
    this._devices = new Map();
    this._pendingMetadata = new Map();
    this._frames = new Map();
    this._frameTimes = new Map();
    this._audio = new Map();
    this._selectedDeviceId = null;
    this._sequence = 0;
    this._receivedFrames = 0;
    this._droppedFrames = 0;
    this._deviceLimitWarned = false;
    this._sessionId = 0;
  }

  start(options = {}) {
    const settings = validateStartOptions(options);
    if (this._pendingReady) return this._pendingReady.promise;
    if (this._child && !this._childExited) {
      return Promise.reject(new MirrorClientError('WirelessHost is already running.', 'MIRROR_ALREADY_RUNNING'));
    }

    this._quality = settings.quality;
    this._receiverName = settings.name;
    this._width = settings.width;
    this._height = settings.height;
    this._fps = 0;
    this._lastError = null;
    this._readyReceived = false;
    const sessionId = ++this._sessionId;
    this._receivedFrames = 0;
    this._droppedFrames = 0;
    this._deviceLimitWarned = false;
    this._clearSessionData();
    this._tearingDown = false;
    this._terminationPromise = null;

    let resolve;
    let reject;
    const promise = new Promise((resolvePromise, rejectPromise) => {
      resolve = resolvePromise;
      reject = rejectPromise;
    });
    this._pendingReady = { promise, resolve, reject };
    this._setPhase('starting');
    this._readyTimer = setTimeout(() => {
      this._fail(new MirrorClientError(`WirelessHost did not send Ready within ${READY_TIMEOUT_MS} ms.`, 'MIRROR_READY_TIMEOUT'));
    }, READY_TIMEOUT_MS);

    try {
      this._openPipeAndSpawn(settings, sessionId);
    } catch (error) {
      this._fail(this._asClientError(error, 'MIRROR_START_FAILED'));
    }
    return promise;
  }

  async stop() {
    if (this._stopPromise) return this._stopPromise;
    this._stopPromise = this._stop().finally(() => { this._stopPromise = null; });
    return this._stopPromise;
  }

  restart() {
    if (this._restartPromise) return this._restartPromise;
    const options = { quality: this._quality, name: this._receiverName };
    let operation;
    operation = (async () => {
      const stopped = await this.stop();
      if (stopped.phase !== 'idle' || stopped.running) {
        throw new MirrorClientError(
          stopped.error || stopped.message || 'WirelessHost did not stop cleanly; refusing to start another receiver.',
          'MIRROR_RESTART_STOP_FAILED',
        );
      }
      return this.start(options);
    })().finally(() => {
      if (this._restartPromise === operation) this._restartPromise = null;
    });
    this._restartPromise = operation;
    return operation;
  }

  getStatus() {
    const selectedFrame = this._selectedDeviceId ? this._frames.get(this._selectedDeviceId) : null;
    const status = {
      phase: this._phase,
      message: this._statusMessage(),
      running: Boolean(this._child && !this._childExited),
      receiverName: this._receiverName,
      quality: this._quality,
      devices: Array.from(this._devices.values(), (device) => ({ ...device })),
      selectedDeviceId: this._selectedDeviceId,
      width: selectedFrame?.width ?? this._width,
      height: selectedFrame?.height ?? this._height,
      fps: this._fps,
      receivedFrames: this._receivedFrames,
      droppedFrames: this._droppedFrames,
      frameAgeMs: selectedFrame ? Math.max(0, Date.now() - selectedFrame.receivedAt) : null,
    };
    if (this._lastError) status.error = this._lastError;
    if (this._child && !this._childExited && Number.isInteger(this._child.pid)) status.pid = this._child.pid;
    return status;
  }

  _statusMessage() {
    switch (this._phase) {
      case 'starting': return '正在启动 AirPlay 接收器';
      case 'waiting': return '请在 iPad 的“屏幕镜像”中选择 Controller Mapping';
      case 'streaming': return '正在接收 AirPlay 镜像';
      case 'error': return `AirPlay 接收器出错：${this._lastError || '未知错误'}`;
      default: return 'AirPlay 接收器未开启';
    }
  }

  getFrame(afterSequence = 0, deviceId) {
    if (!Number.isSafeInteger(afterSequence) || afterSequence < 0) {
      throw new TypeError('afterSequence must be a non-negative safe integer.');
    }
    const id = deviceId === undefined ? this._selectedDeviceId : deviceId;
    if (typeof id !== 'string' || !id) return null;
    const frame = this._frames.get(id);
    if (!frame) return null;
    if (Date.now() - frame.receivedAt > FRAME_FRESHNESS_MS) {
      this._frames.delete(id);
      this._updateObservedFps(Date.now());
      this._refreshPhase();
      this._scheduleStatus();
      return null;
    }
    if (frame.sequence <= afterSequence) return null;
    frame.served = true;
    return {
      sequence: frame.sequence,
      width: frame.width,
      height: frame.height,
      strides: [...frame.strides],
      planeSizes: [...frame.planeSizes],
      data: frame.data,
      receivedAt: frame.receivedAt,
      deviceId: frame.deviceId,
    };
  }

  getAudio(afterSequence = 0, deviceId) {
    if (!Number.isSafeInteger(afterSequence) || afterSequence < 0) {
      throw new TypeError('afterSequence must be a non-negative safe integer.');
    }
    const id = deviceId === undefined ? this._selectedDeviceId : deviceId;
    if (typeof id !== 'string' || !id) return [];
    const now = Date.now();
    const ring = this._audio.get(id);
    if (!ring) return [];
    this._pruneAudio(id, now);
    return ring.chunks
      .filter((chunk) => chunk.sequence > afterSequence)
      .map((chunk) => ({
        sequence: chunk.sequence,
        data: new Uint8Array(chunk.data),
        sampleRate: chunk.sampleRate,
        channels: chunk.channels,
        bitsPerSample: chunk.bitsPerSample,
        deviceId: chunk.deviceId,
      }));
  }

  selectDevice(id) {
    if (typeof id !== 'string' || !id) throw new TypeError('selectDevice requires a non-empty device id.');
    if (!this._devices.has(id)) throw new RangeError(`AirPlay device '${id}' is not connected.`);
    if (id !== this._selectedDeviceId) {
      this._frames.clear();
      this._audio.clear();
      this._frameTimes.clear();
      this._selectedDeviceId = id;
      this._fps = 0;
      this._refreshPhase();
      this._scheduleStatus();
    }
    return this.getStatus();
  }

  _openPipeAndSpawn(settings, sessionId) {
    const pipePath = createPipePath();
    const server = net.createServer((socket) => this._acceptSocket(socket));
    this._server = server;
    server.on('error', (error) => {
      if (!this._tearingDown) this._fail(this._asClientError(error, 'MIRROR_PIPE_ERROR'));
    });
    server.listen(pipePath, () => {
      if (this._tearingDown || this._phase === 'error' || sessionId !== this._sessionId) return;
      try {
        this._spawnHost(pipePath, settings);
      } catch (error) {
        this._fail(this._asClientError(error, 'MIRROR_START_FAILED'));
      }
    });
  }

  _spawnHost(pipePath, settings) {
    const executable = path.join(this.runtimeDir, HOST_EXE);
    const stopEventName = createStopEventName();
    const args = [
      '--pipe', pipePath,
      '--stop-event', stopEventName,
      '--parent-pid', String(process.pid),
      '--name', settings.name,
      '--mode', 'mirror',
      '--width', String(settings.width),
      '--height', String(settings.height),
      '--fps', String(settings.fps),
      '--raop-port', '15001',
      '--airplay-port', '17001',
    ];

    const child = childProcess.spawn(executable, args, {
      cwd: this.runtimeDir,
      windowsHide: true,
      stdio: 'ignore',
    });
    if (!child || typeof child.on !== 'function') {
      throw new MirrorClientError('Could not create the WirelessHost child process.', 'MIRROR_SPAWN_FAILED');
    }
    this._child = child;
    this._childExited = false;
    this._childExitPromise = new Promise((resolve) => { this._resolveChildExit = resolve; });
    child.on('error', (error) => {
      if (!this._tearingDown) this._fail(this._asClientError(error, 'MIRROR_SPAWN_FAILED'));
    });
    child.on('exit', (code, signal) => this._onChildExit(code, signal));
    child.on('close', (code, signal) => this._onChildExit(code, signal));
  }

  _acceptSocket(socket) {
    if (this._tearingDown || this._socket) {
      socket.destroy();
      return;
    }
    this._socket = socket;
    if (typeof socket.setNoDelay === 'function') socket.setNoDelay(true);
    this._parser = new MirrorProtocolParser((message) => this._onMessage(message));
    socket.on('data', (chunk) => {
      if (this._tearingDown || !this._parser) return;
      try {
        this._parser.push(chunk);
      } catch (error) {
        this._fail(this._asClientError(error, 'MIRROR_PROTOCOL_ERROR'));
      }
    });
    socket.on('end', () => {
      if (this._tearingDown || !this._parser) return;
      try {
        this._parser.end();
        this._fail(new MirrorClientError('WirelessHost closed the IPC pipe unexpectedly.', 'MIRROR_PIPE_CLOSED'));
      } catch (error) {
        this._fail(this._asClientError(error, 'MIRROR_PROTOCOL_ERROR'));
      }
    });
    socket.on('error', (error) => {
      if (!this._tearingDown) this._fail(this._asClientError(error, 'MIRROR_PIPE_ERROR'));
    });
    socket.on('close', () => {
      if (!this._tearingDown) this._fail(new MirrorClientError('WirelessHost IPC pipe disconnected unexpectedly.', 'MIRROR_PIPE_CLOSED'));
    });
  }

  _onMessage(message) {
    switch (message.type) {
      case MessageType.READY:
        if (this._readyReceived) return;
        this._readyReceived = true;
        clearTimeout(this._readyTimer);
        this._readyTimer = null;
        this._startHeartbeat();
        this._refreshPhase();
        this._settleReady(null, this.getStatus());
        return;
      case MessageType.LOG:
        this._emitLog(message.payload.toString('utf8'));
        return;
      case MessageType.CONNECTED:
        this._deviceConnected(message);
        return;
      case MessageType.DISCONNECTED:
        this._deviceDisconnected(message.deviceId);
        return;
      case MessageType.DEVICE_INFO:
        this._deviceInfo(message);
        return;
      case MessageType.VIDEO:
        this._cacheFrame(message);
        return;
      case MessageType.AUDIO:
        this._cacheAudio(message);
        return;
      default:
        // Playback-control messages are intentionally ignored by this receiver client.
        return;
    }
  }

  _deviceConnected(message) {
    let device = this._devices.get(message.deviceId);
    if (!device && this._devices.size >= MAX_DEVICES) {
      if (!this._deviceLimitWarned) {
        this._deviceLimitWarned = true;
        this._emitLog(`Ignoring AirPlay device: the ${MAX_DEVICES}-device limit is reached.`);
      }
      return;
    }
    const wasConnected = Boolean(device);
    const wasFirstDevice = this._devices.size === 0;
    const pending = this._pendingMetadata.get(message.deviceId);
    device = {
      id: message.deviceId,
      name: message.deviceName || device?.name || message.deviceId,
      productType: pending?.productType || device?.productType || '',
      osVersion: pending?.osVersion || device?.osVersion || '',
    };
    this._pendingMetadata.delete(message.deviceId);
    this._devices.set(message.deviceId, device);
    if (!wasConnected) {
      this._frames.delete(message.deviceId);
      this._audio.delete(message.deviceId);
      if (wasFirstDevice && !this._selectedDeviceId) {
        this._selectedDeviceId = message.deviceId;
        this._frameTimes.clear();
      }
    }
    this._refreshPhase();
    this._scheduleStatus();
  }

  _deviceInfo(message) {
    const device = this._devices.get(message.deviceId);
    if (device) {
      device.productType = message.productType;
      device.osVersion = message.osVersion;
      this._scheduleStatus();
      return;
    }
    if (this._devices.size + this._pendingMetadata.size < MAX_DEVICES) {
      this._pendingMetadata.set(message.deviceId, {
        productType: message.productType,
        osVersion: message.osVersion,
      });
    }
  }

  _deviceDisconnected(id) {
    this._devices.delete(id);
    this._pendingMetadata.delete(id);
    this._frames.delete(id);
    this._frameTimes.delete(id);
    this._audio.delete(id);
    if (this._selectedDeviceId === id) this._selectedDeviceId = null;
    this._updateObservedFps(Date.now());
    this._refreshPhase();
    this._scheduleStatus();
  }

  _cacheFrame(message) {
    if (!this._devices.has(message.deviceId)) {
      this._droppedFrames += 1;
      this._scheduleStatus();
      return;
    }
    const previous = this._frames.get(message.deviceId);
    // Count a cached frame only when it was replaced before getFrame returned it.
    if (previous && !previous.served) this._droppedFrames += 1;
    const receivedAt = Date.now();
    const frame = {
      sequence: this._nextSequence(),
      width: message.width,
      height: message.height,
      strides: [...message.strides],
      planeSizes: [...message.planeSizes],
      data: message.payload,
      receivedAt,
      deviceId: message.deviceId,
      served: false,
    };
    this._frames.set(message.deviceId, frame);
    this._recordFrameTime(message.deviceId, receivedAt);
    this._receivedFrames += 1;
    this._updateObservedFps(receivedAt);
    this._refreshPhase();
    this._scheduleStatus();
  }

  _cacheAudio(message) {
    if (!this._devices.has(message.deviceId)) return;
    const blockAlign = message.channels * (message.bitsPerSample / 8);
    const maxBytes = Math.floor(message.sampleRate * AUDIO_RETENTION_MS / 1000) * blockAlign;
    const byteLength = Math.min(message.payload.length, maxBytes);
    const alignedLength = byteLength - (byteLength % blockAlign);
    if (alignedLength <= 0) return;
    const data = Buffer.from(message.payload.subarray(message.payload.length - alignedLength));
    const receivedAt = Date.now();
    const durationMs = data.length / (message.sampleRate * blockAlign) * 1000;
    this._pruneAudio(message.deviceId, receivedAt);
    let ring = this._audio.get(message.deviceId);
    if (!ring) {
      ring = { chunks: [], totalDurationMs: 0, totalBytes: 0 };
      this._audio.set(message.deviceId, ring);
    }
    const chunk = {
      sequence: this._nextSequence(),
      data,
      sampleRate: message.sampleRate,
      channels: message.channels,
      bitsPerSample: message.bitsPerSample,
      deviceId: message.deviceId,
      receivedAt,
      durationMs,
    };
    ring.chunks.push(chunk);
    ring.totalDurationMs += durationMs;
    ring.totalBytes += data.length;
    while (ring.chunks.length > AUDIO_MAX_CHUNKS || ring.totalDurationMs > AUDIO_RETENTION_MS || ring.totalBytes > AUDIO_MAX_BYTES) {
      const oldest = ring.chunks.shift();
      ring.totalDurationMs -= oldest.durationMs;
      ring.totalBytes -= oldest.data.length;
    }
    this._refreshPhase();
    this._scheduleStatus();
  }

  _pruneAudio(id, now) {
    const ring = this._audio.get(id);
    if (!ring) return;
    while (ring.chunks.length && now - ring.chunks[0].receivedAt > AUDIO_RETENTION_MS) {
      const oldest = ring.chunks.shift();
      ring.totalDurationMs -= oldest.durationMs;
      ring.totalBytes -= oldest.data.length;
    }
    if (!ring.chunks.length) this._audio.delete(id);
  }

  _nextSequence() {
    if (this._sequence >= Number.MAX_SAFE_INTEGER) {
      throw new MirrorClientError('Local media sequence exhausted.', 'MIRROR_SEQUENCE_EXHAUSTED');
    }
    this._sequence += 1;
    return this._sequence;
  }

  _refreshPhase() {
    if (this._phase === 'error' || this._phase === 'idle') return;
    if (!this._readyReceived) {
      this._setPhase('starting');
      return;
    }
    const selected = this._selectedDeviceId;
    const frame = selected ? this._frames.get(selected) : null;
    const hasFreshVideo = Boolean(frame && this._devices.has(selected) && Date.now() - frame.receivedAt <= FRAME_FRESHNESS_MS);
    this._setPhase(hasFreshVideo ? 'streaming' : 'waiting');
  }

  _startHeartbeat() {
    clearInterval(this._heartbeatTimer);
    this._heartbeatTimer = setInterval(() => this._onHeartbeat(), STATUS_INTERVAL_MS);
    if (typeof this._heartbeatTimer.unref === 'function') this._heartbeatTimer.unref();
  }

  _onHeartbeat() {
    const now = Date.now();
    for (const [id, frame] of this._frames) {
      if (now - frame.receivedAt > FRAME_FRESHNESS_MS) this._frames.delete(id);
    }
    for (const [id, times] of this._frameTimes) {
      const fresh = times.filter((time) => now - time <= 2000);
      if (fresh.length) this._frameTimes.set(id, fresh);
      else this._frameTimes.delete(id);
    }
    this._updateObservedFps(now);
    this._refreshPhase();
    this._scheduleStatus();
  }

  _recordFrameTime(id, at) {
    let times = this._frameTimes.get(id);
    if (!times) {
      times = [];
      this._frameTimes.set(id, times);
    }
    times.push(at);
    while (times.length > 120 || (times.length > 1 && at - times[0] > 2000)) times.shift();
  }

  _updateObservedFps(now) {
    const id = this._selectedDeviceId;
    const frame = id ? this._frames.get(id) : null;
    const times = id ? this._frameTimes.get(id) || [] : [];
    let fps = 0;
    if (frame && now - frame.receivedAt <= FRAME_FRESHNESS_MS && times.length > 1) {
      const spanMs = times[times.length - 1] - times[0];
      if (spanMs > 0) fps = Math.round(((times.length - 1) * 1000 / spanMs) * 10) / 10;
    }
    this._fps = fps;
  }

  _setPhase(phase) {
    if (this._phase === phase) return;
    this._phase = phase;
    this._scheduleStatus();
  }

  _scheduleStatus() {
    const now = Date.now();
    const signature = JSON.stringify(this.getStatus());
    if (signature === this._lastStatusSignature) return;
    const waitMs = Math.max(0, STATUS_INTERVAL_MS - (now - this._lastStatusAt));
    if (waitMs === 0) {
      this._emitStatus(signature);
      return;
    }
    if (this._statusTimer) return;
    this._statusTimer = setTimeout(() => {
      this._statusTimer = null;
      this._emitStatus(JSON.stringify(this.getStatus()));
    }, waitMs);
    if (typeof this._statusTimer.unref === 'function') this._statusTimer.unref();
  }

  _emitStatus(signature) {
    const current = JSON.stringify(this.getStatus());
    if (signature !== current) signature = current;
    if (signature === this._lastStatusSignature) return;
    this._lastStatusSignature = signature;
    this._lastStatusAt = Date.now();
    this.emit('status', this.getStatus());
  }

  _emitLog(text) {
    this.emit('log', text);
    if (this.logCallback) {
      try { this.logCallback(text); } catch { /* A logger must not break the IPC reader. */ }
    }
  }

  _settleReady(error, value) {
    const pending = this._pendingReady;
    if (!pending) return;
    this._pendingReady = null;
    clearTimeout(this._readyTimer);
    this._readyTimer = null;
    if (error) pending.reject(error);
    else pending.resolve(value);
  }

  _fail(error) {
    if (this._tearingDown || this._phase === 'error' || this._phase === 'idle') return;
    const clientError = this._asClientError(error, 'MIRROR_CLIENT_ERROR');
    this._lastError = clientError.message;
    this._setPhase('error');
    this._sessionId += 1;
    this._settleReady(clientError);
    clearTimeout(this._readyTimer);
    this._readyTimer = null;
    clearInterval(this._heartbeatTimer);
    this._heartbeatTimer = null;
    this._clearSessionData();
    this._tearingDown = true;
    this._closeTransport();
    this._terminationPromise = this._terminateOwnedChild(STOP_TIMEOUT_MS).then((exited) => {
      if (!exited) this._lastError = `${clientError.message} WirelessHost did not exit after it was terminated.`;
      this._finishProcessCleanup();
      this._scheduleStatus();
    });
  }

  _onChildExit(code, signal) {
    if (this._childExited) return;
    this._childExited = true;
    if (this._resolveChildExit) this._resolveChildExit({ code, signal });
    if (this._tearingDown || this._phase === 'idle' || this._phase === 'error') {
      this._closeTransport();
      return;
    }
    const detail = signal ? `signal ${signal}` : `exit code ${code}`;
    this._fail(new MirrorClientError(`WirelessHost exited unexpectedly (${detail}).`, 'MIRROR_HOST_EXITED'));
  }

  async _stop() {
    this._settleReady(new MirrorClientError('MirrorClient.start was cancelled by stop().', 'MIRROR_START_CANCELLED'));
    clearTimeout(this._readyTimer);
    this._readyTimer = null;
    clearInterval(this._heartbeatTimer);
    this._heartbeatTimer = null;
    this._tearingDown = true;
    this._sessionId += 1;
    this._closeTransport();

    let exited = true;
    if (this._terminationPromise) {
      exited = await this._terminationPromise.then(() => this._childExited, () => false);
    } else {
      exited = await this._terminateOwnedChild(STOP_TIMEOUT_MS);
    }
    this._clearSessionData();
    this._readyReceived = false;
    this._lastError = exited ? null : 'WirelessHost did not exit within 4 seconds after the IPC pipe was closed.';
    this._finishProcessCleanup();
    this._tearingDown = false;
    this._setPhase(exited ? 'idle' : 'error');
    return this.getStatus();
  }

  _closeTransport() {
    const socket = this._socket;
    const server = this._server;
    this._socket = null;
    this._server = null;
    this._parser = null;
    if (socket && typeof socket.destroy === 'function') {
      try { socket.destroy(); } catch { /* Continue with the server and child cleanup. */ }
    }
    if (server && typeof server.close === 'function') {
      const closeServer = () => {
        try { server.close(); } catch { /* It may already be closed. */ }
      };
      if (server.listening === false && typeof server.once === 'function') server.once('listening', closeServer);
      else closeServer();
    }
  }

  async _terminateOwnedChild(timeoutMs) {
    const child = this._child;
    if (!child || this._childExited) return true;
    const startedAt = Date.now();
    const graceMs = Math.max(0, timeoutMs - Math.min(300, Math.floor(timeoutMs / 4)));
    let exited = await waitForExit(this._childExitPromise, graceMs);
    if (!exited && !this._childExited && child === this._child && typeof child.kill === 'function') {
      try { child.kill(); } catch { /* The process may have exited concurrently. */ }
      const remainingMs = Math.max(0, timeoutMs - (Date.now() - startedAt));
      exited = await waitForExit(this._childExitPromise, remainingMs);
    }
    return exited || this._childExited;
  }

  _finishProcessCleanup() {
    if (this._childExited) {
      this._child = null;
      this._childExitPromise = null;
      this._resolveChildExit = null;
    }
    this._parser = null;
    clearTimeout(this._readyTimer);
    this._readyTimer = null;
    clearInterval(this._heartbeatTimer);
    this._heartbeatTimer = null;
  }

  _clearSessionData() {
    this._devices.clear();
    this._pendingMetadata.clear();
    this._frames.clear();
    this._frameTimes.clear();
    this._audio.clear();
    this._selectedDeviceId = null;
    this._fps = 0;
  }

  _asClientError(error, fallbackCode) {
    if (error instanceof MirrorClientError) return error;
    const message = error && typeof error.message === 'string' ? error.message : String(error);
    const wrapped = new MirrorClientError(message, error && typeof error.code === 'string' ? error.code : fallbackCode);
    if (error && error.name === 'MirrorProtocolError') wrapped.name = error.name;
    return wrapped;
  }
}

module.exports = { MirrorClient, MirrorClientError };
