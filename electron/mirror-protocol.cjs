'use strict';

const { TextDecoder } = require('node:util');

const HEADER_BYTES = 392;
const IPC_MAGIC = 0x50414d49;
const IPC_VERSION = 7;
const MAX_PAYLOAD_BYTES = 64 * 1024 * 1024;
const MAX_DIMENSION = 8192;
const MAX_AUDIO_SAMPLE_RATE = 192000;
const MAX_AUDIO_CHANNELS = 8;
const MAX_AUDIO_TEXT_BYTES = 1024 * 1024;

const MessageType = Object.freeze({
  READY: 1,
  CONNECTED: 2,
  DISCONNECTED: 3,
  VIDEO: 4,
  AUDIO: 5,
  LOG: 6,
  DEVICE_INFO: 7,
  MEDIA_PLAY: 8,
  MEDIA_STOP: 9,
  PLAYBACK_STATE: 10,
  MEDIA_PAUSE: 11,
  MEDIA_RESUME: 12,
  MEDIA_SEEK: 13,
  MEDIA_STOP_REQUEST: 14,
  MEDIA_VOLUME: 15,
});

const KNOWN_MESSAGE_TYPES = new Set(Object.values(MessageType));
const utf8Decoder = new TextDecoder('utf-8', { fatal: true });

class MirrorProtocolError extends Error {
  constructor(message, code = 'MIRROR_PROTOCOL_ERROR') {
    super(message);
    this.name = 'MirrorProtocolError';
    this.code = code;
  }
}

function fail(message, code) {
  throw new MirrorProtocolError(message, code);
}

function readFixedText(header, offset, length, fieldName) {
  const field = header.subarray(offset, offset + length);
  const terminator = field.indexOf(0);
  const bytes = terminator < 0 ? field : field.subarray(0, terminator);
  let text;
  try {
    text = utf8Decoder.decode(bytes);
  } catch {
    fail(`Invalid UTF-8 in ${fieldName}.`, 'MIRROR_INVALID_TEXT');
  }
  if (/[\u0000-\u001f\u007f]/u.test(text)) {
    fail(`Control character in ${fieldName}.`, 'MIRROR_INVALID_TEXT');
  }
  return text;
}

function parseHeader(header) {
  if (!Buffer.isBuffer(header) || header.length !== HEADER_BYTES) {
    fail('IPC header must be exactly 392 bytes.', 'MIRROR_INVALID_HEADER');
  }
  const magic = header.readUInt32LE(0);
  const version = header.readUInt16LE(4);
  const type = header.readUInt16LE(6);
  const payloadSize = header.readUInt32LE(8);

  if (magic !== IPC_MAGIC) fail('IPC magic does not match IMAP.', 'MIRROR_BAD_MAGIC');
  if (version !== IPC_VERSION) fail(`Unsupported IPC version ${version}.`, 'MIRROR_BAD_VERSION');
  if (!KNOWN_MESSAGE_TYPES.has(type)) fail(`Unknown IPC message type ${type}.`, 'MIRROR_BAD_MESSAGE_TYPE');
  if (payloadSize > MAX_PAYLOAD_BYTES) {
    fail(`IPC payload exceeds ${MAX_PAYLOAD_BYTES} bytes.`, 'MIRROR_PAYLOAD_TOO_LARGE');
  }

  const width = header.readUInt32LE(12);
  const height = header.readUInt32LE(16);
  const strides = [header.readUInt32LE(20), header.readUInt32LE(24), header.readUInt32LE(28)];
  const planeSizes = [header.readUInt32LE(32), header.readUInt32LE(36), header.readUInt32LE(40)];
  const sampleRate = header.readUInt32LE(44);
  const channels = header.readUInt16LE(48);
  const bitsPerSample = header.readUInt16LE(50);

  const message = {
    type,
    payloadSize,
    width,
    height,
    strides,
    planeSizes,
    sampleRate,
    channels,
    bitsPerSample,
    deviceId: readFixedText(header, 104, 64, 'device id'),
    deviceName: readFixedText(header, 168, 128, 'device name'),
    productType: readFixedText(header, 296, 64, 'product type'),
    osVersion: readFixedText(header, 360, 32, 'OS version'),
  };

  if ([MessageType.READY, MessageType.CONNECTED, MessageType.DISCONNECTED, MessageType.DEVICE_INFO].includes(type) && payloadSize !== 0) {
    fail('This IPC control message must not contain a payload.', 'MIRROR_UNEXPECTED_PAYLOAD');
  }

  if ([MessageType.CONNECTED, MessageType.DISCONNECTED, MessageType.DEVICE_INFO, MessageType.VIDEO, MessageType.AUDIO].includes(type) && !message.deviceId) {
    fail('Device IPC message is missing its device id.', 'MIRROR_MISSING_DEVICE_ID');
  }

  if (type === MessageType.VIDEO) validateVideoHeader(message);
  if (type === MessageType.AUDIO) validateAudioHeader(message);
  if (type === MessageType.LOG && payloadSize > MAX_AUDIO_TEXT_BYTES) {
    fail('IPC log payload exceeds the 1 MiB text limit.', 'MIRROR_TEXT_TOO_LARGE');
  }

  return message;
}

function validateVideoHeader(message) {
  const { width, height, strides, planeSizes, payloadSize } = message;
  if (payloadSize === 0 || width === 0 || height === 0 || width > MAX_DIMENSION || height > MAX_DIMENSION) {
    fail('I420 frame dimensions or payload size are invalid.', 'MIRROR_INVALID_VIDEO');
  }

  const chromaWidth = Math.ceil(width / 2);
  const chromaHeight = Math.ceil(height / 2);
  const rowCounts = [height, chromaHeight, chromaHeight];
  const minimumRowBytes = [width, chromaWidth, chromaWidth];
  let totalPlaneBytes = 0;

  for (let plane = 0; plane < 3; plane += 1) {
    const stride = strides[plane];
    const planeSize = planeSizes[plane];
    if (stride < minimumRowBytes[plane] || stride > MAX_PAYLOAD_BYTES || planeSize === 0 || planeSize > MAX_PAYLOAD_BYTES) {
      fail(`I420 plane ${plane} has an invalid stride or size.`, 'MIRROR_INVALID_VIDEO_PLANE');
    }
    const minimumPlaneSize = stride * rowCounts[plane];
    if (!Number.isSafeInteger(minimumPlaneSize) || minimumPlaneSize > MAX_PAYLOAD_BYTES || planeSize < minimumPlaneSize) {
      fail(`I420 plane ${plane} is shorter than its declared stride and height.`, 'MIRROR_INVALID_VIDEO_PLANE');
    }
    totalPlaneBytes += planeSize;
  }

  if (totalPlaneBytes > payloadSize) {
    fail('I420 planes extend beyond the declared payload.', 'MIRROR_INVALID_VIDEO_BOUNDS');
  }
}

function validateAudioHeader(message) {
  const { payloadSize, sampleRate, channels, bitsPerSample } = message;
  if (payloadSize === 0 || sampleRate < 8000 || sampleRate > MAX_AUDIO_SAMPLE_RATE || channels < 1 || channels > MAX_AUDIO_CHANNELS || ![16, 32].includes(bitsPerSample)) {
    fail('PCM audio format is outside the supported bounds.', 'MIRROR_INVALID_AUDIO');
  }
  const blockAlign = channels * (bitsPerSample / 8);
  if (payloadSize % blockAlign !== 0) {
    fail('PCM payload is not aligned to a complete sample frame.', 'MIRROR_INVALID_AUDIO_BOUNDS');
  }
}

class MirrorProtocolParser {
  constructor(onMessage) {
    if (typeof onMessage !== 'function') throw new TypeError('MirrorProtocolParser requires an onMessage callback.');
    this.onMessage = onMessage;
    this.headerBuffer = Buffer.allocUnsafe(HEADER_BYTES);
    this.headerOffset = 0;
    this.currentMessage = null;
    this.payloadOffset = 0;
    this.ended = false;
  }

  push(chunk) {
    if (this.ended) fail('Cannot append data after IPC parser end.', 'MIRROR_PARSER_ENDED');
    if (!Buffer.isBuffer(chunk)) chunk = Buffer.from(chunk);
    let offset = 0;

    while (offset < chunk.length) {
      if (!this.currentMessage) {
        const count = Math.min(HEADER_BYTES - this.headerOffset, chunk.length - offset);
        chunk.copy(this.headerBuffer, this.headerOffset, offset, offset + count);
        this.headerOffset += count;
        offset += count;
        if (this.headerOffset < HEADER_BYTES) continue;

        const parsed = parseHeader(this.headerBuffer);
        this.currentMessage = { ...parsed, payload: Buffer.allocUnsafe(parsed.payloadSize) };
        this.payloadOffset = 0;
        this.headerOffset = 0;
        if (parsed.payloadSize === 0) this._dispatch();
        continue;
      }

      const remaining = this.currentMessage.payloadSize - this.payloadOffset;
      const count = Math.min(remaining, chunk.length - offset);
      chunk.copy(this.currentMessage.payload, this.payloadOffset, offset, offset + count);
      this.payloadOffset += count;
      offset += count;
      if (this.payloadOffset === this.currentMessage.payloadSize) this._dispatch();
    }
  }

  end() {
    if (this.ended) return;
    this.ended = true;
    if (this.currentMessage || this.headerOffset !== 0) {
      this.currentMessage = null;
      this.headerOffset = 0;
      this.payloadOffset = 0;
      fail('IPC pipe ended in the middle of a message.', 'MIRROR_TRUNCATED_MESSAGE');
    }
  }

  _dispatch() {
    const message = this.currentMessage;
    this.currentMessage = null;
    this.payloadOffset = 0;
    this.onMessage(message);
  }
}

module.exports = {
  HEADER_BYTES,
  IPC_MAGIC,
  IPC_VERSION,
  MAX_PAYLOAD_BYTES,
  MessageType,
  MirrorProtocolError,
  MirrorProtocolParser,
  parseHeader,
  validateAudioHeader,
  validateVideoHeader,
};
