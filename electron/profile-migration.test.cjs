const { test } = require('node:test');
const assert = require('node:assert/strict');
const { migrateRightStickPress } = require('./profile-migration.cjs');

test('adds RS at the custom right stick center while retaining all calibration', () => {
  const original = { name: '美职篮全明星 · custom', right_stick: { center: [.72, .61], radius: [.04, .06] }, buttons: { a: [.8, .9] } };
  const result = migrateRightStickPress(original);
  assert.equal(result.changed, true);
  assert.deepEqual(result.profile.buttons.rs, [.72, .61]);
  assert.deepEqual(result.profile.buttons.a, original.buttons.a);
  assert.equal(result.profile.right_stick, original.right_stick);
  assert.equal(original.buttons.rs, undefined);
  assert.equal(migrateRightStickPress(result.profile).changed, false);
});

test('does not replace customized RS, unrelated games or profiles without a right stick', () => {
  for (const profile of [
    { name: 'Other game', right_stick: { center: [.5, .5] }, buttons: {} },
    { name: '美职篮全明星', right_stick: null, buttons: {} },
    { name: '美职篮全明星', right_stick: { center: [.5, .5] }, buttons: { rs: [.7, .7] } },
  ]) assert.equal(migrateRightStickPress(profile).changed, false);
});
