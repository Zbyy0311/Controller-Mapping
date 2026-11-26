'use strict';

const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const os = require('node:os');
const path = require('node:path');
const {
  DEFAULT_FLOAT_WINDOW_SETTINGS,
  MAX_SETTINGS_BYTES,
  normalizeFloatWindowSettings,
  readFloatWindowSettings,
  writeFloatWindowSettings,
} = require('./float-window-settings.cjs');

function makeSettingsFile(t) {
  const directory = fs.mkdtempSync(path.join(os.tmpdir(), 'controller-float-settings-'));
  t.after(() => fs.rmSync(directory, { recursive: true, force: true }));
  return path.join(directory, 'nested', 'float-window-settings.json');
}

test('floating-window settings default to a 16px rounded, opaque, always-on-top window', () => {
  assert.deepEqual(normalizeFloatWindowSettings({}), { ...DEFAULT_FLOAT_WINDOW_SETTINGS });
});

test('floating-window settings accept only bounded presentation values', () => {
  assert.deepEqual(normalizeFloatWindowSettings({
    alwaysOnTop: false,
    rounded: false,
    cornerRadius: 24,
    opacity: 0.8,
    width: 900,
    height: 500,
    udid: 'must-not-be-persisted',
  }), {
    alwaysOnTop: false,
    rounded: false,
    cornerRadius: 24,
    opacity: 0.8,
    width: 900,
    height: 500,
  });
  assert.deepEqual(normalizeFloatWindowSettings({
    alwaysOnTop: 'yes', rounded: 1, cornerRadius: 999, opacity: 0.1, width: -1, height: 99999,
  }), { ...DEFAULT_FLOAT_WINDOW_SETTINGS });
  assert.throws(() => normalizeFloatWindowSettings([]), /JSON object/);
  assert.throws(() => normalizeFloatWindowSettings({ version: 2 }), /version/);
});

test('floating-window settings persist atomically and round-trip the allowlisted fields', (t) => {
  const filePath = makeSettingsFile(t);
  assert.deepEqual(readFloatWindowSettings(filePath), { ...DEFAULT_FLOAT_WINDOW_SETTINGS });
  const result = writeFloatWindowSettings(filePath, {
    alwaysOnTop: false, rounded: true, cornerRadius: 12, opacity: 0.9, width: 720, height: 405,
    deviceId: 'private-device-value',
  });
  assert.deepEqual(result, {
    alwaysOnTop: false, rounded: true, cornerRadius: 12, opacity: 0.9, width: 720, height: 405,
  });
  assert.deepEqual(readFloatWindowSettings(filePath), result);
  const saved = fs.readFileSync(filePath, 'utf8');
  assert.match(saved, /"version": 1/);
  assert.doesNotMatch(saved, /private-device-value|deviceId/);
  assert.deepEqual(fs.readdirSync(path.dirname(filePath)), ['float-window-settings.json']);

  const updated = { ...result, rounded: false, opacity: 0.7 };
  writeFloatWindowSettings(filePath, updated);
  assert.deepEqual(readFloatWindowSettings(filePath), updated);
  assert.deepEqual(fs.readdirSync(path.dirname(filePath)), ['float-window-settings.json']);
});

test('malformed and oversized floating-window settings fail closed for the caller', (t) => {
  const filePath = makeSettingsFile(t);
  fs.mkdirSync(path.dirname(filePath), { recursive: true });
  fs.writeFileSync(filePath, '{invalid', 'utf8');
  assert.throws(() => readFloatWindowSettings(filePath), SyntaxError);
  fs.writeFileSync(filePath, ' '.repeat(MAX_SETTINGS_BYTES + 1), 'utf8');
  assert.throws(() => readFloatWindowSettings(filePath), /exceed/);
});
