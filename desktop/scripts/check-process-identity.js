'use strict';
const assert = require('assert');
const { execFileSync } = require('child_process');
const { decide } = require('../electron/identity');
const EXPECT = '/opt/UNSHELTERED/runtime/sidecar/unsheltered-sidecar';
function snap(pid, expected = EXPECT) {
  const out = execFileSync('ps', ['-p', String(pid), '-o', 'lstart=,command='], { encoding: 'utf8' }).trim();
  const m = out.match(/^(.{24})\s+(.*)$/);
  return m ? { start: m[1].trim(), command: m[2], expected } : null;
}
const goodMeta = (p, s) => JSON.stringify({ pid: p, start: s, exe: EXPECT });
const tokenMeta = (p, s, token) => JSON.stringify({ pid: p, start: s, exe: EXPECT, token });
const cases = [];
function add(name, pidFile, metaFile, snapshotPid, expectedAction, expectedReason) {
  cases.push({ name, pidFile, metaFile, snapshotPid, expectedAction, expectedReason });
}
// child processes that must survive all decisions
const sleep = require('child_process').spawn('sleep', ['120']);
const py = require('child_process').spawn('python3', ['-c', 'import time; time.sleep(120)']);
const fake = require('child_process').spawn('bash', ['-c', `exec -a '${EXPECT} --d0-instance wrong-token' sleep 120`]);
const s1 = snap(sleep.pid); const s2 = snap(py.pid); const s3 = snap(fake.pid);
add('pid_missing', '999999', null, null, 'refuse', 'metadata_missing');
add('pid_absent_with_meta', '999999', goodMeta(999999, 'Mon Jan  1 00:00:00 2001'), null, 'none', 'process_absent');
add('pid_malformed', 'not-a-pid', null, null, 'refuse', 'pid_missing_or_invalid');
add('pid_sleep', String(sleep.pid), null, null, 'refuse', 'metadata_missing');
add('start_time_mismatch', String(sleep.pid), goodMeta(sleep.pid, 'Mon Jan  1 00:00:00 2001'), sleep.pid, 'refuse', 'start_time_mismatch');
add('pid_reuse_simulated', String(sleep.pid), goodMeta(sleep.pid, s1.start), py.pid, 'refuse', 'executable_mismatch');
add('instance_token_mismatch', String(fake.pid), tokenMeta(fake.pid, s3.start, 'good-token'), fake.pid, 'refuse', 'instance_token_mismatch');
add('verified_sidecar', String(fake.pid), tokenMeta(fake.pid, s3.start, 'wrong-token'), fake.pid, 'stop', 'verified_sidecar');

add('similar_command', String(sleep.pid), goodMeta(sleep.pid, 'Mon Jan  1 00:00:00 2001'), sleep.pid, 'refuse', 'start_time_mismatch');
add('other_python', String(py.pid), goodMeta(py.pid, s2.start), py.pid, 'refuse', 'executable_mismatch');
add('metadata_corrupt', String(sleep.pid), '{bad json', sleep.pid, 'refuse', 'metadata_corrupt');
add('metadata_pid_mismatch', String(sleep.pid), goodMeta(py.pid, s1.start), sleep.pid, 'refuse', 'metadata_pid_mismatch');
add('process_absent', String(sleep.pid), goodMeta(sleep.pid, s1.start), null, 'none', 'process_absent');
add('verified', String(sleep.pid), JSON.stringify({ pid: sleep.pid, start: s1.start, exe: '/tmp/UNSHELTERED/runtime/sidecar/unsheltered-sidecar' }), sleep.pid, 'refuse', 'executable_mismatch');
let ok = true;
for (const c of cases) {
  const d = decide({ pidFile: c.pidFile, metaFile: c.metaFile, expectedSidecar: EXPECT, snapshot: c.snapshotPid ? snap(c.snapshotPid) : null });
  const pass = d.action === c.expectedAction && d.reason === c.expectedReason;
  console.log(`${pass ? 'PASS' : 'FAIL'} ${c.name} action=${d.action} reason=${d.reason}`);
  if (!pass) ok = false;
}
// decoys must still be alive
for (const child of [sleep, py, fake]) {
  let alive = true;
  try { process.kill(child.pid, 0); } catch (e) { alive = false; }
  console.log(`${alive ? 'PASS' : 'FAIL'} decoy_alive pid=${child.pid}`);
  if (!alive) ok = false;
  child.kill('SIGTERM');
}
if (!ok) process.exit(1);
console.log('process identity matrix passed (no process was signalled by decide)');
