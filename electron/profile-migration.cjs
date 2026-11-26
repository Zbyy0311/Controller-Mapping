'use strict';

function migrateRightStickPress(profile) {
  if (!profile || typeof profile !== 'object' || !profile.name?.startsWith('美职篮全明星') ||
      !profile.right_stick || !Array.isArray(profile.right_stick.center) ||
      !profile.buttons || Object.hasOwn(profile.buttons, 'rs')) return { profile, changed: false };
  return {
    profile: { ...profile, buttons: { ...profile.buttons, rs: [...profile.right_stick.center] } },
    changed: true,
  };
}

module.exports = { migrateRightStickPress };
