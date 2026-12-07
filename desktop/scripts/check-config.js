'use strict';
const assert = require('assert');
const { resolvePgAuth } = require('../electron/config');
assert.deepStrictEqual(resolvePgAuth({ UNSHELTERED_D0_ENV: 'D0_PROTOTYPE' }), { profile: 'D0_PROTOTYPE', auth: 'trust', prototype: true });
assert.deepStrictEqual(resolvePgAuth({ UNSHELTERED_D0_ENV: 'DEVELOPMENT' }), { profile: 'DEVELOPMENT', auth: 'scram-sha-256', prototype: false });
assert.deepStrictEqual(resolvePgAuth({ UNSHELTERED_D0_ENV: 'PRODUCTION', UNSHELTERED_D0_PG_AUTH: 'scram-sha-256' }), { profile: 'PRODUCTION', auth: 'scram-sha-256', prototype: false });
assert.throws(() => resolvePgAuth({ UNSHELTERED_D0_ENV: 'PRODUCTION', UNSHELTERED_D0_PG_AUTH: 'trust' }), /refusing PRODUCTION/);
assert.throws(() => resolvePgAuth({ UNSHELTERED_D0_ENV: 'UNKNOWN' }), /unknown UNSHELTERED environment/);
console.log('config checks passed');
