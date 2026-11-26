'use strict';

const test = require('node:test');
const assert = require('node:assert/strict');
const {
  HEADER_BYTES,
  IPC_MAGIC,
  IPC_VERSION,
  MAX_PAYLOAD_BYTES,
  MessageType,
  MirrorProtocolParser,
} = require('./mirror-protocol.cjs');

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
  magic = IPC_MAGIC,
  version = IPC_VERSION,
} = {}) {
  const body = Buffer.from(payload);
  const header = Buffer.alloc(HEADER_BYTES);
  header.writeUInt32LE(magic, 0);
  header.writeUInt16LE(version, 4);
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

function validVideo(overrides = {}) {
  return encodeMessage(MessageType.VIDEO, {
    payload: Buffer.from(Array.from({ length: 24 }, (_, index) => index)),
    width: 4,
    height: 4,
    strides: [4, 2, 2],
    planeSizes: [16, 4, 4],
    deviceId: 'ipad-1',
    deviceName: 'Living Room iPad',
    senderSequence: 999999n,
    ...overrides,
  });
}

test('parses fragmented IPC headers, fragmented I420 payloads, and consecutive messages', () => {
  const messages = [];
  const parser = new MirrorProtocolParser((message) => messages.push(message));
  const ready = encodeMessage(MessageType.READY);
  const frame = validVideo();
  const wire = Buffer.concat([ready, frame]);

  parser.push(wire.subarray(0, 17));
  parser.push(wire.subarray(17, HEADER_BYTES + 9));
  parser.push(wire.subarray(HEADER_BYTES + 9));

  assert.equal(messages.length, 2);
  assert.equal(messages[0].type, MessageType.READY);
  assert.equal(messages[1].deviceId, 'ipad-1');
  assert.equal(messages[1].deviceName, 'Living Room iPad');
  assert.deepEqual(messages[1].strides, [4, 2, 2]);
  assert.deepEqual(messages[1].planeSizes, [16, 4, 4]);
  assert.equal(messages[1].payload.length, 24);
  assert.deepEqual([...messages[1].payload.subarray(0, 4)], [0, 1, 2, 3]);
});

test('validates I420 plane stride, plane bounds, dimensions, and the payload cap before allocation', () => {
  const badStride = validVideo({ strides: [3, 2, 2] });
  const badPlane = validVideo({ planeSizes: [15, 4, 4] });
  const badBounds = validVideo({ payload: Buffer.alloc(23) });
  const badDimensions = validVideo({ width: 8193 });

  for (const [wire, code] of [
    [badStride, 'MIRROR_INVALID_VIDEO_PLANE'],
    [badPlane, 'MIRROR_INVALID_VIDEO_PLANE'],
    [badBounds, 'MIRROR_INVALID_VIDEO_BOUNDS'],
    [badDimensions, 'MIRROR_INVALID_VIDEO'],
  ]) {
    const parser = new MirrorProtocolParser(() => assert.fail('Invalid frame was dispatched.'));
    assert.throws(() => parser.push(wire), { code });
  }

  const oversizedHeader = Buffer.alloc(HEADER_BYTES);
  oversizedHeader.writeUInt32LE(IPC_MAGIC, 0);
  oversizedHeader.writeUInt16LE(IPC_VERSION, 4);
  oversizedHeader.writeUInt16LE(MessageType.LOG, 6);
  oversizedHeader.writeUInt32LE(MAX_PAYLOAD_BYTES + 1, 8);
  assert.throws(() => new MirrorProtocolParser(() => {}).push(oversizedHeader), { code: 'MIRROR_PAYLOAD_TOO_LARGE' });
});

test('rejects bad magic/version, malformed PCM, and truncated pipe messages', () => {
  const parser = new MirrorProtocolParser(() => {});
  assert.throws(() => parser.push(encodeMessage(MessageType.READY, { magic: 0 })), { code: 'MIRROR_BAD_MAGIC' });
  assert.throws(() => new MirrorProtocolParser(() => {}).push(encodeMessage(MessageType.READY, { version: 6 })), { code: 'MIRROR_BAD_VERSION' });

  const malformedAudio = encodeMessage(MessageType.AUDIO, {
    payload: Buffer.alloc(3),
    sampleRate: 48000,
    channels: 2,
    bitsPerSample: 16,
    deviceId: 'ipad-1',
  });
  assert.throws(() => new MirrorProtocolParser(() => {}).push(malformedAudio), { code: 'MIRROR_INVALID_AUDIO_BOUNDS' });

  const truncated = new MirrorProtocolParser(() => {});
  truncated.push(validVideo().subarray(0, HEADER_BYTES + 2));
  assert.throws(() => truncated.end(), { code: 'MIRROR_TRUNCATED_MESSAGE' });
});

test('accepts bounded PCM16 and PCM32 payloads with complete sample frames', () => {
  const parsed = [];
  const parser = new MirrorProtocolParser((message) => parsed.push(message));
  parser.push(Buffer.concat([
    encodeMessage(MessageType.AUDIO, {
      payload: Buffer.alloc(8), sampleRate: 48000, channels: 2, bitsPerSample: 16, deviceId: 'ipad-1',
    }),
    encodeMessage(MessageType.AUDIO, {
      payload: Buffer.alloc(16), sampleRate: 96000, channels: 2, bitsPerSample: 32, deviceId: 'ipad-1',
    }),
  ]));
  assert.equal(parsed.length, 2);
  assert.equal(parsed[0].bitsPerSample, 16);
  assert.equal(parsed[1].bitsPerSample, 32);
});
