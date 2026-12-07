'use strict';

// Pure decision function: never signals a process. The caller may act only on
// action === 'stop'. Anything uncertain is 'refuse'.
function decide({ pidFile, metaFile, expectedSidecar, snapshot }) {
  const pid = Number.parseInt(String(pidFile || '').trim(), 10);
  if (!Number.isInteger(pid) || pid <= 1) {
    return { action: 'refuse', reason: 'pid_missing_or_invalid', pid: null };
  }
  if (!metaFile) return { action: 'refuse', reason: 'metadata_missing', pid };
  let meta;
  try { meta = JSON.parse(metaFile); } catch (e) { return { action: 'refuse', reason: 'metadata_corrupt', pid }; }
  if (!meta || meta.pid !== pid) return { action: 'refuse', reason: 'metadata_pid_mismatch', pid };
  if (!snapshot) return { action: 'none', reason: 'process_absent', pid };
  if (!meta.start || snapshot.start !== meta.start) {
    return { action: 'refuse', reason: 'start_time_mismatch', pid };
  }
  if (!snapshot.command || !snapshot.command.includes(expectedSidecar)) {
    return { action: 'refuse', reason: 'executable_mismatch', pid };
  }
  if (meta.token && !snapshot.command.includes(meta.token)) {
    return { action: 'refuse', reason: 'instance_token_mismatch', pid };
  }
  return { action: 'stop', reason: 'verified_sidecar', pid, start: snapshot.start };
}

module.exports = { decide };
