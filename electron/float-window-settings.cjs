'use strict';

const fs = require('node:fs');
const path = require('node:path');
const { randomUUID } = require('node:crypto');

const SETTINGS_VERSION = 1;
const MAX_SETTINGS_BYTES = 8 * 1024;
const FLOAT_CORNER_RADII = Object.freeze([8, 12, 16, 20, 24]);
const FLOAT_OPACITY_PRESETS = Object.freeze([1, 0.9, 0.8, 0.7]);
const DEFAULT_FLOAT_WINDOW_SETTINGS = Object.freeze({
  alwaysOnTop: true,
  rounded: true,
  cornerRadius: 16,
  opacity: 1,
  width: 480,
  height: 270,
});

function normalizeFloatWindowSettings(value) {
  if (!value || typeof value !== 'object' || Array.isArray(value)) {
    throw new TypeError('Floating-window settings must be a JSON object.');
  }
  if (value.version !== undefined && value.version !== SETTINGS_VERSION) {
    throw new Error(`Unsupported floating-window settings version: ${String(value.version)}.`);
  }

  return {
    alwaysOnTop: typeof value.alwaysOnTop === 'boolean' ? value.alwaysOnTop : DEFAULT_FLOAT_WINDOW_SETTINGS.alwaysOnTop,
    rounded: typeof value.rounded === 'boolean' ? value.rounded : DEFAULT_FLOAT_WINDOW_SETTINGS.rounded,
    cornerRadius: FLOAT_CORNER_RADII.includes(value.cornerRadius) ? value.cornerRadius : DEFAULT_FLOAT_WINDOW_SETTINGS.cornerRadius,
    opacity: FLOAT_OPACITY_PRESETS.includes(value.opacity) ? value.opacity : DEFAULT_FLOAT_WINDOW_SETTINGS.opacity,
    width: Number.isInteger(value.width) && value.width >= 260 && value.width <= 3200
      ? value.width : DEFAULT_FLOAT_WINDOW_SETTINGS.width,
    height: Number.isInteger(value.height) && value.height >= 180 && value.height <= 3200
      ? value.height : DEFAULT_FLOAT_WINDOW_SETTINGS.height,
  };
}

function readFloatWindowSettings(filePath) {
  let content;
  try {
    content = fs.readFileSync(filePath, 'utf8');
  } catch (error) {
    if (error && error.code === 'ENOENT') return { ...DEFAULT_FLOAT_WINDOW_SETTINGS };
    throw error;
  }
  if (Buffer.byteLength(content, 'utf8') > MAX_SETTINGS_BYTES) {
    throw new Error(`Floating-window settings exceed ${MAX_SETTINGS_BYTES} bytes.`);
  }
  const parsed = JSON.parse(content);
  return normalizeFloatWindowSettings(parsed);
}

function writeFloatWindowSettings(filePath, value) {
  const settings = normalizeFloatWindowSettings(value);
  const directory = path.dirname(filePath);
  const temporaryPath = `${filePath}.tmp-${process.pid}-${randomUUID()}`;
  let descriptor;
  try {
    fs.mkdirSync(directory, { recursive: true, mode: 0o700 });
    descriptor = fs.openSync(temporaryPath, 'wx', 0o600);
    fs.writeFileSync(descriptor, `${JSON.stringify({ version: SETTINGS_VERSION, ...settings }, null, 2)}\n`, 'utf8');
    fs.fsyncSync(descriptor);
    fs.closeSync(descriptor);
    descriptor = undefined;
    fs.renameSync(temporaryPath, filePath);
    return settings;
  } catch (error) {
    if (descriptor !== undefined) {
      try { fs.closeSync(descriptor); } catch { /* Preserve the original write error. */ }
    }
    try { fs.rmSync(temporaryPath, { force: true }); } catch { /* Preserve the original write error. */ }
    throw error;
  }
}

module.exports = {
  DEFAULT_FLOAT_WINDOW_SETTINGS,
  FLOAT_CORNER_RADII,
  FLOAT_OPACITY_PRESETS,
  MAX_SETTINGS_BYTES,
  normalizeFloatWindowSettings,
  readFloatWindowSettings,
  writeFloatWindowSettings,
};
