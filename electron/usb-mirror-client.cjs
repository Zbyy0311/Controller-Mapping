'use strict';

const { EventEmitter } = require('node:events');
const net = require('node:net');
const { TextDecoder } = require('node:util');

const HEADER_BYTES = 16;
const MAGIC = Buffer.from('CMU1', 'ascii');
const VERSION = 1;
const KIND_STATUS = 1;
const KIND_VIDEO = 2;
const KIND_AUDIO = 3;
const MAX_META_BYTES = 16 * 1024;
const MAX_DATA_BYTES = 64 * 1024 * 1024;
const MAX_DIMENSION = 8192;
const FRAME_FRESHNESS_MS = 1_500;
const AUDIO_RETENTION_MS = 250;
const AUDIO_MAX_BYTES = 2 * 1024 * 1024;
const AUDIO_MAX_CHUNKS = 128;
const STATUS_INTERVAL_MS = 500;
const HEARTBEAT_INTERVAL_MS = 500;
const START_RPC_TIMEOUT_MS = 15_000;
// Let the broker's 30s owned cleanup finish or report its own pending barrier.
const STOP_RPC_TIMEOUT_MS = 35_000;
const NATIVE_STOP_RPC_TIMEOUT_MS = 50_000;
const CONNECT_TIMEOUT_MS = 10_000;
const SOCKET_TIMEOUT_MS = 30_000;
const MESSAGE_TIMEOUT_MS = 15_000;
const utf8Decoder = new TextDecoder('utf-8', { fatal: true });
const CANCELLED = Symbol('usb mirror start cancelled');

class UsbMirrorClientError extends Error {
  constructor(message, code = 'USB_MIRROR_ERROR') {
    super(message);
    this.name = 'UsbMirrorClientError';
    this.code = code;
  }
}

function protocolError(message, code = 'USB_MIRROR_PROTOCOL_ERROR') {
  return new UsbMirrorClientError(message, code);
}

function isRecord(value) {
  return value !== null && typeof value === 'object' && !Array.isArray(value);
}

function validateDeviceId(value, field = 'deviceId') {
  if (typeof value !== 'string' || !value.trim() || value.length > 256 || /[\u0000-\u001f\u007f]/u.test(value)) {
    throw protocolError(`${field} must be a non-empty device id.`, 'USB_MIRROR_INVALID_METADATA');
  }
  return value;
}

function validateInteger(value, field, minimum, maximum) {
  if (!Number.isSafeInteger(value) || value < minimum || value > maximum) {
    throw protocolError(`${field} is outside its allowed bounds.`, 'USB_MIRROR_INVALID_METADATA');
  }
  return value;
}

function parseMetadata(bytes) {
  let text;
  try {
    text = utf8Decoder.decode(bytes);
    return JSON.parse(text);
  } catch {
    throw protocolError('USB mirror metadata is not valid UTF-8 JSON.', 'USB_MIRROR_INVALID_METADATA');
  }
}

function validateMetadata(kind, metadata, dataLength) {
  if (!isRecord(metadata)) throw protocolError('USB mirror metadata must be a JSON object.', 'USB_MIRROR_INVALID_METADATA');

  if (kind === KIND_STATUS) {
    if (dataLength !== 0) throw protocolError('Status messages cannot contain binary data.', 'USB_MIRROR_INVALID_LENGTH');
    return;
  }

  validateInteger(metadata.sequence, 'sequence', 0, Number.MAX_SAFE_INTEGER);
  validateDeviceId(metadata.deviceId);

  if (kind === KIND_VIDEO) {
    validateInteger(metadata.width, 'width', 1, MAX_DIMENSION);
    validateInteger(metadata.height, 'height', 1, MAX_DIMENSION);
    if (!Array.isArray(metadata.strides) || metadata.strides.length !== 3
      || !Array.isArray(metadata.planeSizes) || metadata.planeSizes.length !== 3
      || typeof metadata.fullRange !== 'boolean') {
      throw protocolError('I420 metadata must declare three planes and a fullRange flag.', 'USB_MIRROR_INVALID_METADATA');
    }

    const chromaWidth = Math.ceil(metadata.width / 2);
    const chromaHeight = Math.ceil(metadata.height / 2);
    const minimumRows = [metadata.height, chromaHeight, chromaHeight];
    const minimumRowBytes = [metadata.width, chromaWidth, chromaWidth];
    let totalPlaneBytes = 0;
    for (let index = 0; index < 3; index += 1) {
      const stride = validateInteger(metadata.strides[index], `strides[${index}]`, minimumRowBytes[index], MAX_DATA_BYTES);
      const planeSize = validateInteger(metadata.planeSizes[index], `planeSizes[${index}]`, 1, MAX_DATA_BYTES);
      const minimumPlaneSize = stride * minimumRows[index];
      if (!Number.isSafeInteger(minimumPlaneSize) || planeSize < minimumPlaneSize || planeSize > dataLength) {
        throw protocolError(`I420 plane ${index} exceeds its declared bounds.`, 'USB_MIRROR_INVALID_VIDEO_BOUNDS');
      }
      totalPlaneBytes += planeSize;
    }
    if (dataLength <= 0 || totalPlaneBytes > dataLength || dataLength > MAX_DATA_BYTES) {
      throw protocolError('I420 payload does not contain all declared planes.', 'USB_MIRROR_INVALID_VIDEO_BOUNDS');
    }
    return;
  }

  if (kind === KIND_AUDIO) {
    validateInteger(metadata.sampleRate, 'sampleRate', 8_000, 192_000);
    validateInteger(metadata.channels, 'channels', 1, 8);
    if (metadata.bitsPerSample !== 16 && metadata.bitsPerSample !== 32) {
      throw protocolError('bitsPerSample must be 16 or 32.', 'USB_MIRROR_INVALID_METADATA');
    }
    const blockAlign = metadata.channels * (metadata.bitsPerSample / 8);
    if (dataLength <= 0 || dataLength > MAX_DATA_BYTES || dataLength % blockAlign !== 0) {
      throw protocolError('PCM data length must contain complete sample frames.', 'USB_MIRROR_INVALID_AUDIO_BOUNDS');
    }
    return;
  }

  throw protocolError(`Unknown USB mirror packet kind ${kind}.`, 'USB_MIRROR_UNKNOWN_KIND');
}

// Incremental parser: declared lengths are checked before allocating payload storage.
class UsbMirrorProtocolParser {
  constructor(onMessage) {
    this.onMessage = onMessage;
    this.header = Buffer.allocUnsafe(HEADER_BYTES);
    this.headerOffset = 0;
    this.current = null;
  }

  get pending() {
    return this.headerOffset > 0 || this.current !== null;
  }

  push(chunk) {
    if (!Buffer.isBuffer(chunk)) chunk = Buffer.from(chunk);
    let offset = 0;

    while (offset < chunk.length) {
      if (!this.current) {
        const count = Math.min(HEADER_BYTES - this.headerOffset, chunk.length - offset);
        chunk.copy(this.header, this.headerOffset, offset, offset + count);
        this.headerOffset += count;
        offset += count;
        if (this.headerOffset !== HEADER_BYTES) continue;

        if (!this.header.subarray(0, 4).equals(MAGIC)) throw protocolError('USB mirror magic must be CMU1.', 'USB_MIRROR_BAD_MAGIC');
        const version = this.header.readUInt8(4);
        if (version !== VERSION) throw protocolError(`Unsupported USB mirror version ${version}.`, 'USB_MIRROR_BAD_VERSION');
        const kind = this.header.readUInt8(5);
        if (![KIND_STATUS, KIND_VIDEO, KIND_AUDIO].includes(kind)) {
          throw protocolError(`Unknown USB mirror packet kind ${kind}.`, 'USB_MIRROR_UNKNOWN_KIND');
        }
        const flags = this.header.readUInt16LE(6);
        if (flags !== 0) throw protocolError('USB mirror flags must be zero.', 'USB_MIRROR_INVALID_FLAGS');
        const metaLength = this.header.readUInt32LE(8);
        const dataLength = this.header.readUInt32LE(12);
        if (metaLength === 0 || metaLength > MAX_META_BYTES) {
          throw protocolError(`USB metadata length must be between 1 and ${MAX_META_BYTES} bytes.`, 'USB_MIRROR_INVALID_LENGTH');
        }
        if (dataLength > MAX_DATA_BYTES) {
          throw protocolError(`USB payload exceeds ${MAX_DATA_BYTES} bytes.`, 'USB_MIRROR_PAYLOAD_TOO_LARGE');
        }
        if (kind === KIND_STATUS && dataLength !== 0) {
          throw protocolError('Status messages cannot contain binary data.', 'USB_MIRROR_INVALID_LENGTH');
        }

        this.current = {
          kind,
          dataLength,
          meta: Buffer.allocUnsafe(metaLength),
          metaOffset: 0,
          data: null,
          dataOffset: 0,
          metadata: null,
        };
        this.headerOffset = 0;
        continue;
      }

      if (this.current.metaOffset < this.current.meta.length) {
        const remaining = this.current.meta.length - this.current.metaOffset;
        const count = Math.min(remaining, chunk.length - offset);
        chunk.copy(this.current.meta, this.current.metaOffset, offset, offset + count);
        this.current.metaOffset += count;
        offset += count;
        if (this.current.metaOffset < this.current.meta.length) continue;

        this.current.metadata = parseMetadata(this.current.meta);
        validateMetadata(this.current.kind, this.current.metadata, this.current.dataLength);
        if (this.current.kind === KIND_STATUS) {
          this._dispatch(null);
          continue;
        }
        this.current.data = Buffer.allocUnsafe(this.current.dataLength);
      }

      const remaining = this.current.dataLength - this.current.dataOffset;
      const count = Math.min(remaining, chunk.length - offset);
      chunk.copy(this.current.data, this.current.dataOffset, offset, offset + count);
      this.current.dataOffset += count;
      offset += count;
      if (this.current.dataOffset === this.current.dataLength) this._dispatch(this.current.data);
    }
  }

  _dispatch(data) {
    const current = this.current;
    this.current = null;
    this.onMessage({ kind: current.kind, metadata: current.metadata, data });
  }
}

function validateStartOptions(options) {
  if (!isRecord(options)) throw new TypeError('UsbMirrorClient.start options must be an object.');
  const udid = validateDeviceId(options.udid, 'udid');
  const quality = options.quality === undefined ? 'sharp' : options.quality;
  if (!['sharp', 'balanced', 'native'].includes(quality)) throw new TypeError("quality must be 'sharp', 'balanced', or 'native'.");
  return { udid, quality };
}

function cancellationError() {
  return new UsbMirrorClientError('USB mirror start was cancelled by stop().', 'USB_MIRROR_START_CANCELLED');
}

class UsbMirrorClient extends EventEmitter {
  constructor({ request } = {}) {
    super();
    if (typeof request !== 'function') throw new TypeError('UsbMirrorClient requires a backend request(method, params, options) function.');
    this.request = request;
    this._phase = 'idle';
    this._quality = 'sharp';
    this._udid = null;
    this._selectedDeviceId = null;
    this._backendStatus = { phase: 'idle', running: false, devices: [] };
    this._lastError = null;
    this._receivedFrames = 0;
    this._droppedFrames = 0;
    this._sequence = 0;
    this._fps = 0;
    this._frame = null;
    this._frameTimes = [];
    this._audio = [];
    this._session = null;
    this._startPromise = null;
    this._stopPromise = null;
    this._stopping = false;
    this._pendingBackendStop = null;
    this._heartbeatTimer = null;
    this._statusTimer = null;
    this._lastStatusAt = 0;
    this._lastStatusSignature = null;
  }

  start(options = {}) {
    const settings = validateStartOptions(options);
    if (this._stopPromise) return this._stopPromise.then(() => this.start(settings));
    if (this._startPromise) {
      if (this._udid === settings.udid && this._quality === settings.quality) return this._startPromise;
      return Promise.reject(new UsbMirrorClientError('A different USB mirror start is already in progress.', 'USB_MIRROR_ALREADY_RUNNING'));
    }
    if (this._session) return Promise.reject(new UsbMirrorClientError('USB mirror is already running.', 'USB_MIRROR_ALREADY_RUNNING'));

    const session = {
      id: Symbol('usb mirror session'),
      udid: settings.udid,
      cancelled: false,
      socket: null,
      parser: null,
      connectTimer: null,
      messageTimer: null,
      startRpc: null,
      stopRpc: null,
      cancel: null,
      cancelPromise: null,
      connected: false,
    };
    session.cancelPromise = new Promise((resolve) => { session.cancel = () => resolve(CANCELLED); });
    this._session = session;
    this._udid = settings.udid;
    this._selectedDeviceId = settings.udid;
    this._quality = settings.quality;
    this._lastError = null;
    this._receivedFrames = 0;
    this._droppedFrames = 0;
    this._fps = 0;
    this._clearMedia();
    this._backendStatus = { phase: 'starting', running: false, devices: [] };
    this._setPhase('starting');
    this._emitLog(`Starting USB mirror for ${settings.udid} (${settings.quality}).`);

    const promise = this._startSession(session, settings)
      .finally(() => { if (this._startPromise === promise) this._startPromise = null; });
    this._startPromise = promise;
    return promise;
  }

  async _startSession(session, settings) {
    try {
      if (this._pendingBackendStop) await Promise.race([this._pendingBackendStop, session.cancelPromise]);
      this._assertActive(session);

      session.startRpc = Promise.resolve().then(() => this.request(
        'usb_mirror_start',
        { udid: settings.udid, quality: settings.quality },
        { timeoutMs: START_RPC_TIMEOUT_MS },
      ));
      const response = await Promise.race([session.startRpc, session.cancelPromise]);
      if (response === CANCELLED) throw cancellationError();
      this._assertActive(session);
      const endpoint = this._validateStartResponse(response);
      this._applyBackendStatus(response.status);
      if (this._phase === 'error') {
        throw new UsbMirrorClientError(response.status.error || response.status.message || 'USB mirror broker failed to start.', 'USB_MIRROR_REMOTE_ERROR');
      }

      await this._connectAndAuthenticate(session, endpoint);
      this._assertActive(session);
      session.connected = true;
      this._startHeartbeat();
      this._refreshPhase();
      this._scheduleStatus();
      this._emitLog('USB mirror stream authenticated over loopback.');
      return this.getStatus();
    } catch (error) {
      if (session.error) throw session.error;
      if (session.cancelled || this._session !== session) throw cancellationError();
      this._failSession(session, error);
      throw error instanceof UsbMirrorClientError ? error : new UsbMirrorClientError(error?.message || String(error), 'USB_MIRROR_START_FAILED');
    }
  }

  _validateStartResponse(response) {
    if (!isRecord(response) || !Number.isInteger(response.port) || response.port < 1 || response.port > 65_535
      || typeof response.token !== 'string' || !response.token || response.token.length > 4096
      || !isRecord(response.status)) {
      throw new UsbMirrorClientError('usb_mirror_start returned an invalid loopback endpoint.', 'USB_MIRROR_INVALID_START_RESPONSE');
    }
    return { port: response.port, token: response.token };
  }

  _connectAndAuthenticate(session, endpoint) {
    return new Promise((resolve, reject) => {
      let settled = false;
      const finish = (error) => {
        if (settled) return;
        settled = true;
        clearTimeout(session.connectTimer);
        session.connectTimer = null;
        if (error) reject(error);
        else resolve();
      };
      const socket = net.createConnection({ host: '127.0.0.1', port: endpoint.port });
      session.socket = socket;
      session.parser = new UsbMirrorProtocolParser((message) => this._onMessage(session, message));
      socket.setNoDelay(true);
      socket.setTimeout(SOCKET_TIMEOUT_MS);
      socket.on('data', (chunk) => {
        if (!this._isActive(session)) return;
        try {
          session.parser.push(chunk);
          clearTimeout(session.messageTimer);
          session.messageTimer = null;
          if (session.parser.pending) {
            session.messageTimer = setTimeout(() => this._failSession(session,
              new UsbMirrorClientError('Timed out while receiving a USB mirror packet.', 'USB_MIRROR_MESSAGE_TIMEOUT')),
            MESSAGE_TIMEOUT_MS);
            if (typeof session.messageTimer.unref === 'function') session.messageTimer.unref();
          }
        } catch (error) {
          this._failSession(session, error);
        }
      });
      socket.on('connect', () => {
        if (!this._isActive(session)) return finish(cancellationError());
        const authLine = `${JSON.stringify({ token: endpoint.token })}\n`;
        socket.write(authLine, (error) => finish(error || undefined));
      });
      socket.on('error', (error) => {
        finish(error);
        this._failSession(session, new UsbMirrorClientError(`USB mirror socket error: ${error.message}`, 'USB_MIRROR_SOCKET_ERROR'));
      });
      socket.on('timeout', () => {
        const error = new UsbMirrorClientError('USB mirror socket timed out.', 'USB_MIRROR_SOCKET_TIMEOUT');
        finish(error);
        this._failSession(session, error);
      });
      socket.on('end', () => {
        const error = new UsbMirrorClientError('USB mirror server closed the stream.', 'USB_MIRROR_SOCKET_CLOSED');
        finish(error);
        this._failSession(session, error);
      });
      socket.on('close', () => {
        if (this._isActive(session)) this._failSession(session,
          new UsbMirrorClientError('USB mirror socket disconnected unexpectedly.', 'USB_MIRROR_SOCKET_CLOSED'));
      });
      session.connectTimer = setTimeout(() => {
        const error = new UsbMirrorClientError('Timed out connecting to the USB mirror loopback port.', 'USB_MIRROR_CONNECT_TIMEOUT');
        finish(error);
        this._failSession(session, error);
      }, CONNECT_TIMEOUT_MS);
      if (typeof session.connectTimer.unref === 'function') session.connectTimer.unref();
      session.cancelPromise.then((value) => { if (value === CANCELLED) finish(cancellationError()); });
    });
  }

  _onMessage(session, message) {
    if (!this._isActive(session)) return;
    if (message.kind === KIND_STATUS) {
      this._applyBackendStatus(message.metadata);
      if (message.metadata.phase === 'error') {
        const description = message.metadata.error || message.metadata.message || 'USB mirror broker reported an error.';
        this._failSession(session, new UsbMirrorClientError(String(description), 'USB_MIRROR_REMOTE_ERROR'));
        return;
      }
      this._refreshPhase();
      this._scheduleStatus();
      return;
    }

    if (message.kind === KIND_VIDEO) {
      this._cacheFrame(message.metadata, message.data);
      return;
    }
    if (message.kind === KIND_AUDIO) this._cacheAudio(message.metadata, message.data);
  }

  _cacheFrame(metadata, data) {
    if (this._selectedDeviceId && metadata.deviceId !== this._selectedDeviceId) {
      this._droppedFrames += 1;
      this._scheduleStatus();
      return;
    }
    if (this._sequence >= Number.MAX_SAFE_INTEGER) {
      this._failSession(this._session, new UsbMirrorClientError('Local media sequence exhausted.', 'USB_MIRROR_SEQUENCE_EXHAUSTED'));
      return;
    }
    if (this._frame && !this._frame.served) this._droppedFrames += 1;
    const receivedAt = Date.now();
    this._sequence += 1;
    this._frame = {
      sequence: this._sequence,
      sourceSequence: metadata.sequence,
      deviceId: metadata.deviceId,
      width: metadata.width,
      height: metadata.height,
      strides: [...metadata.strides],
      planeSizes: [...metadata.planeSizes],
      fullRange: metadata.fullRange,
      producedAtMs: Number.isFinite(metadata.producedAtMs) ? metadata.producedAtMs : null,
      data,
      receivedAt,
      served: false,
    };
    this._receivedFrames += 1;
    this._frameTimes.push(receivedAt);
    while (this._frameTimes.length > 120 || (this._frameTimes.length > 1 && receivedAt - this._frameTimes[0] > 2_000)) {
      this._frameTimes.shift();
    }
    this._updateObservedFps(receivedAt);
    this._refreshPhase();
    this._scheduleStatus();
  }

  _cacheAudio(metadata, payload) {
    if (this._selectedDeviceId && metadata.deviceId !== this._selectedDeviceId) return;
    if (this._sequence >= Number.MAX_SAFE_INTEGER) {
      this._failSession(this._session, new UsbMirrorClientError('Local media sequence exhausted.', 'USB_MIRROR_SEQUENCE_EXHAUSTED'));
      return;
    }
    const blockAlign = metadata.channels * (metadata.bitsPerSample / 8);
    const maxBytes = Math.floor(metadata.sampleRate * AUDIO_RETENTION_MS / 1000) * blockAlign;
    const byteLength = Math.min(payload.length, maxBytes);
    const alignedLength = byteLength - (byteLength % blockAlign);
    if (alignedLength <= 0) return;
    const data = Buffer.from(payload.subarray(payload.length - alignedLength));
    const receivedAt = Date.now();
    const durationMs = data.length / (metadata.sampleRate * blockAlign) * 1000;
    this._pruneAudio(receivedAt);
    this._sequence += 1;
    this._audio.push({
      sequence: this._sequence,
      data,
      sampleRate: metadata.sampleRate,
      channels: metadata.channels,
      bitsPerSample: metadata.bitsPerSample,
      deviceId: metadata.deviceId,
      receivedAt,
      durationMs,
    });
    while (this._audio.length > AUDIO_MAX_CHUNKS
      || this._audio.reduce((sum, chunk) => sum + chunk.durationMs, 0) > AUDIO_RETENTION_MS
      || this._audio.reduce((sum, chunk) => sum + chunk.data.length, 0) > AUDIO_MAX_BYTES) {
      this._audio.shift();
    }
    this._scheduleStatus();
  }

  _applyBackendStatus(status) {
    const next = { ...status, source: 'usb', audioSupported: false };
    if (Object.hasOwn(next, 'selectedDeviceId')) {
      const selected = typeof next.selectedDeviceId === 'string' && next.selectedDeviceId ? next.selectedDeviceId : null;
      if (selected !== this._selectedDeviceId) {
        this._selectedDeviceId = selected;
        this._clearMedia();
        this._fps = 0;
      }
    }
    this._backendStatus = next;
    if (typeof next.phase === 'string') this._phase = next.phase;
  }

  _pruneAudio(now) {
    while (this._audio.length && now - this._audio[0].receivedAt > AUDIO_RETENTION_MS) this._audio.shift();
  }

  _clearMedia() {
    this._frame = null;
    this._frameTimes = [];
    this._audio = [];
  }

  _startHeartbeat() {
    clearInterval(this._heartbeatTimer);
    this._heartbeatTimer = setInterval(() => this._onHeartbeat(), HEARTBEAT_INTERVAL_MS);
    if (typeof this._heartbeatTimer.unref === 'function') this._heartbeatTimer.unref();
  }

  _onHeartbeat() {
    const now = Date.now();
    if (this._frame && now - this._frame.receivedAt > FRAME_FRESHNESS_MS) this._frame = null;
    this._frameTimes = this._frameTimes.filter((time) => now - time <= 2_000);
    this._pruneAudio(now);
    this._updateObservedFps(now);
    this._refreshPhase();
    this._scheduleStatus();
  }

  _updateObservedFps(now) {
    const fresh = this._frame && now - this._frame.receivedAt <= FRAME_FRESHNESS_MS;
    const spanMs = this._frameTimes.length > 1 ? this._frameTimes.at(-1) - this._frameTimes[0] : 0;
    this._fps = fresh && spanMs > 0
      ? Math.round(((this._frameTimes.length - 1) * 1_000 / spanMs) * 10) / 10
      : 0;
  }

  _refreshPhase() {
    if (this._phase === 'error' || this._phase === 'idle') return;
    if (typeof this._backendStatus.phase === 'string' && this._backendStatus.phase) {
      this._setPhase(this._backendStatus.phase);
    }
  }

  getStatus() {
    const frame = this._frame;
    const status = {
      ...this._backendStatus,
      phase: this._phase,
      message: this._stopping
        ? '正在停止 USB 镜像…'
        : this._backendStatus.phase === this._phase && typeof this._backendStatus.message === 'string'
          ? this._backendStatus.message
          : this._statusMessage(),
      source: 'usb',
      audioSupported: false,
      running: Boolean(this._session && (this._session.connected || this._backendStatus.running)),
      quality: this._quality,
      devices: Array.isArray(this._backendStatus.devices) ? this._backendStatus.devices : [],
      selectedDeviceId: this._selectedDeviceId,
      width: frame?.width ?? this._backendStatus.width ?? 0,
      height: frame?.height ?? this._backendStatus.height ?? 0,
      fps: this._fps,
      receivedFrames: this._receivedFrames,
      droppedFrames: this._droppedFrames,
      frameAgeMs: frame ? Math.max(0, Date.now() - frame.receivedAt) : null,
    };
    if (this._lastError) status.error = this._lastError;
    else delete status.error;
    return status;
  }

  _statusMessage() {
    if (this._phase === 'starting') return '正在启动 USB 镜像';
    if (this._phase === 'waiting') return '正在等待 USB 视频帧';
    if (this._phase === 'streaming') return '正在接收 USB 实时画面';
    if (this._phase === 'error') return `USB 镜像出错：${this._lastError || '未知错误'}`;
    return 'USB 镜像未开启';
  }

  getFrame(afterSequence = 0, deviceId) {
    if (!Number.isSafeInteger(afterSequence) || afterSequence < 0) throw new TypeError('afterSequence must be a non-negative safe integer.');
    const id = deviceId === undefined ? this._selectedDeviceId : deviceId;
    if (typeof id !== 'string' || !id || !this._frame || this._frame.deviceId !== id) return null;
    if (Date.now() - this._frame.receivedAt > FRAME_FRESHNESS_MS) {
      this._frame = null;
      this._updateObservedFps(Date.now());
      this._refreshPhase();
      this._scheduleStatus();
      return null;
    }
    if (this._frame.sequence <= afterSequence) return null;
    this._frame.served = true;
    return {
      sequence: this._frame.sequence,
      sourceSequence: this._frame.sourceSequence,
      width: this._frame.width,
      height: this._frame.height,
      strides: [...this._frame.strides],
      planeSizes: [...this._frame.planeSizes],
      fullRange: this._frame.fullRange,
      data: this._frame.data,
      receivedAt: this._frame.receivedAt,
      producedAtMs: this._frame.producedAtMs,
      servedAt: Date.now(),
      deviceId: this._frame.deviceId,
    };
  }

  getAudio(afterSequence = 0, deviceId) {
    if (!Number.isSafeInteger(afterSequence) || afterSequence < 0) throw new TypeError('afterSequence must be a non-negative safe integer.');
    const id = deviceId === undefined ? this._selectedDeviceId : deviceId;
    if (typeof id !== 'string' || !id) return [];
    this._pruneAudio(Date.now());
    return this._audio.filter((chunk) => chunk.deviceId === id && chunk.sequence > afterSequence).map((chunk) => ({
      sequence: chunk.sequence,
      data: new Uint8Array(chunk.data),
      sampleRate: chunk.sampleRate,
      channels: chunk.channels,
      bitsPerSample: chunk.bitsPerSample,
      deviceId: chunk.deviceId,
      receivedAt: chunk.receivedAt,
    }));
  }

  selectDevice(id) {
    if (typeof id !== 'string' || !id) throw new TypeError('selectDevice requires a non-empty device id.');
    const devices = Array.isArray(this._backendStatus.devices) ? this._backendStatus.devices : [];
    const isKnown = id === this._udid || devices.some((device) => device && (device.id === id || device.deviceId === id || device.udid === id));
    if (!isKnown) throw new RangeError(`USB mirror device '${id}' is not connected.`);
    if (id !== this._selectedDeviceId) {
      this._selectedDeviceId = id;
      this._clearMedia();
      this._fps = 0;
      this._refreshPhase();
      this._scheduleStatus();
    }
    return this.getStatus();
  }

  stop() {
    if (this._stopPromise) return this._stopPromise;
    const session = this._session;
    if (session) {
      session.cancelled = true;
      session.cancel?.();
      this._closeSession(session);
    }
    clearInterval(this._heartbeatTimer);
    this._heartbeatTimer = null;
    this._clearMedia();
    this._fps = 0;
    this._stopping = true;
    this._scheduleStatus();

    const pendingStop = session
      ? this._stopBackend(session)
      : this._pendingBackendStop || Promise.resolve().then(() => this.request('usb_mirror_stop', {}, { timeoutMs: this._quality === 'native' ? NATIVE_STOP_RPC_TIMEOUT_MS : STOP_RPC_TIMEOUT_MS }));
    const promise = (async () => {
      let result;
      try {
        result = await pendingStop;
      } catch (error) {
        this._lastError = error?.message || String(error);
        this._backendStatus = { ...this._backendStatus, phase: 'error' };
        delete this._backendStatus.message;
        // Keep the owned session so running remains truthful and a later stop can retry.
        if (session) session.stopRpc = null;
        this._setPhase('error');
        this._stopping = false;
        this._emitLog(`USB mirror stop failed: ${this._lastError}`);
        return this.getStatus();
      }

      const remoteStatus = isRecord(result?.status)
        ? result.status
        : isRecord(result) && typeof result.phase === 'string' ? result : null;
      if (remoteStatus) {
        this._applyBackendStatus(remoteStatus);
        if (typeof remoteStatus.phase !== 'string') this._phase = 'idle';
        if (this._phase === 'error') this._lastError = remoteStatus.error || remoteStatus.message || 'USB mirror broker reported a stop error.';
        else this._lastError = null;
      } else {
        this._backendStatus = { ...this._backendStatus, phase: 'idle', running: false, selectedDeviceId: null };
        this._selectedDeviceId = null;
        this._lastError = null;
        this._phase = 'idle';
      }
      if (this._session === session) this._session = null;
      this._stopping = false;
      this._scheduleStatus();
      return this.getStatus();
    })()
      .finally(() => {
        if (this._pendingBackendStop === pendingStop) this._pendingBackendStop = null;
        if (this._stopPromise === promise) this._stopPromise = null;
      });
    this._stopPromise = promise;
    return promise;
  }

  _stopBackend(session) {
    if (session.stopRpc) return session.stopRpc;
    session.stopRpc = (async () => {
      if (session.startRpc) await session.startRpc.catch(() => {});
      return this.request('usb_mirror_stop', {}, { timeoutMs: this._quality === 'native' ? NATIVE_STOP_RPC_TIMEOUT_MS : STOP_RPC_TIMEOUT_MS });
    })();
    this._pendingBackendStop = session.stopRpc;
    return session.stopRpc;
  }

  _failSession(session, error) {
    if (!session || this._session !== session) return;
    const clientError = error instanceof UsbMirrorClientError
      ? error
      : new UsbMirrorClientError(error?.message || String(error), 'USB_MIRROR_ERROR');
    this._session = null;
    session.cancelled = true;
    session.cancel?.();
    this._closeSession(session);
    clearInterval(this._heartbeatTimer);
    this._heartbeatTimer = null;
    this._clearMedia();
    this._fps = 0;
    this._lastError = clientError.message;
    this._backendStatus = { ...this._backendStatus, phase: 'error', running: false };
    delete this._backendStatus.message;
    session.error = clientError;
    this._setPhase('error');
    this._emitLog(`USB mirror stopped after an error: ${clientError.message}`);
    const cleanup = this._stopBackend(session);
    this._pendingBackendStop = cleanup;
    cleanup.catch((stopError) => this._emitLog(`USB mirror cleanup failed: ${stopError?.message || String(stopError)}`));
  }

  _closeSession(session) {
    clearTimeout(session.connectTimer);
    clearTimeout(session.messageTimer);
    session.connectTimer = null;
    session.messageTimer = null;
    const socket = session.socket;
    session.socket = null;
    session.parser = null;
    if (socket && !socket.destroyed) socket.destroy();
  }

  _assertActive(session) {
    if (!this._isActive(session)) throw cancellationError();
  }

  _isActive(session) {
    return this._session === session && !session.cancelled;
  }

  _setPhase(phase) {
    if (this._phase === phase) return;
    this._phase = phase;
    this._scheduleStatus();
  }

  _scheduleStatus() {
    const signature = JSON.stringify(this.getStatus());
    if (signature === this._lastStatusSignature) return;
    const delay = Math.max(0, STATUS_INTERVAL_MS - (Date.now() - this._lastStatusAt));
    if (delay === 0) {
      this._emitStatus(signature);
      return;
    }
    if (this._statusTimer) return;
    this._statusTimer = setTimeout(() => {
      this._statusTimer = null;
      this._emitStatus(JSON.stringify(this.getStatus()));
    }, delay);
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

  _emitLog(message) {
    this.emit('log', String(message));
  }
}

module.exports = {
  UsbMirrorClient,
  UsbMirrorClientError,
  UsbMirrorProtocolParser,
  HEADER_BYTES,
  MAX_META_BYTES,
  MAX_DATA_BYTES,
  FRAME_FRESHNESS_MS,
  AUDIO_RETENTION_MS,
};
