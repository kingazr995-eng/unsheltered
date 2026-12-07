'use strict';

// D0 prototype, development and production are deliberately separate.
// A production build must never silently inherit D0's isolated `trust` mode.
const DEFAULT_AUTH = {
  D0_PROTOTYPE: 'trust',
  DEVELOPMENT: 'scram-sha-256',
  PRODUCTION: 'scram-sha-256',
};

function resolvePgAuth(env = process.env) {
  const profile = env.UNSHELTERED_D0_ENV || 'D0_PROTOTYPE';
  if (!Object.prototype.hasOwnProperty.call(DEFAULT_AUTH, profile)) {
    throw new Error('unknown UNSHELTERED environment: ' + profile);
  }
  const auth = env.UNSHELTERED_D0_PG_AUTH || DEFAULT_AUTH[profile];
  if (profile === 'PRODUCTION' && auth === 'trust') {
    throw new Error('refusing PRODUCTION with PostgreSQL trust authentication');
  }
  if (!['trust', 'scram-sha-256'].includes(auth)) {
    throw new Error('unsupported PostgreSQL auth method: ' + auth);
  }
  return { profile, auth, prototype: profile === 'D0_PROTOTYPE' };
}

module.exports = { DEFAULT_AUTH, resolvePgAuth };
