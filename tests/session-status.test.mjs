import test from 'node:test';
import assert from 'node:assert/strict';
import { mergeStatus, statusError, stopMessage } from '../ui/session-status.ts';

test('a delayed stop keeps the session running and does not claim release', () => {
  const state = mergeStatus({ running: true, phase: 'running' }, { running: true, phase: 'stopping' });
  assert.equal(state.running, true);
  assert.match(stopMessage(state).text, /等待后端确认/);
});

test('idle summary overrides the last running frame and clears obsolete contacts', () => {
  const state = mergeStatus({}, { running: false, phase: 'idle', lastStatus: { running: true, phase: 'running', active: [{ identity: 1 }] }, releaseSucceeded: true });
  assert.equal(state.running, false);
  assert.equal(state.phase, 'idle');
  assert.deepEqual(state.active, []);
  assert.match(stopMessage(state).text, /触点已释放/);
});

test('release failure and lost backend are never reported as successful release', () => {
  const state = { running: false, phase: 'idle', releaseSucceeded: false, error: { code: 'release_failed', message: '释放失败' } };
  assert.deepEqual(stopMessage(state), { text: '释放失败', error: true });
  assert.match(statusError({ phase: 'unavailable' }), /无法确认/);
  assert.equal(stopMessage({ running: false, phase: 'idle' }).text, '映射已停止。');
});
