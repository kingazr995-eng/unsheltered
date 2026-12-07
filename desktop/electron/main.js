'use strict';
const { app, BrowserWindow, session, dialog } = require('electron');
const { spawn, spawnSync } = require('child_process');
const path = require('path');
const fs = require('fs');
const net = require('net');
const crypto = require('crypto');
const { resolvePgAuth } = require('./config');
const { decide: decideSidecar } = require('./identity');
const pgAuth = resolvePgAuth();

const logFile = process.env.UNSHELTERED_D0_LOG || '/tmp/unsheltered-d0-electron.log';
const log = (m) => { try { require('fs').appendFileSync(logFile, new Date().toISOString() + ' ' + m + '\n'); } catch (e) {} };
process.on('uncaughtException', (e) => log('uncaught ' + (e && e.stack || e)));
process.on('unhandledRejection', (e) => log('unhandled ' + (e && e.stack || e)));
const isDev = !app.isPackaged;
const root = isDev ? path.join(__dirname, '..') : process.resourcesPath;
const runtime = path.join(root, 'runtime');
const pgBin = path.join(runtime, 'pgsql', 'bin');
const sidecar = isDev
  ? path.join(__dirname, '..', 'dist', 'unsheltered-sidecar', 'unsheltered-sidecar')
  : path.join(runtime, 'sidecar', 'unsheltered-sidecar', 'unsheltered-sidecar');

let mainWindow = null;
let sidecarProc = null;
let pgProc = null;
let pgData = null;
let pgPort = null;
let httpPort = null;
let baseUrl = null;
let authHeader = null;
let quitting = false;
let ready = false;
let healthTimer = null;

function freePort() {
  return new Promise((resolve, reject) => {
    const s = net.createServer();
    s.listen(0, '127.0.0.1', () => { const p = s.address().port; s.close(() => resolve(p)); });
    s.on('error', reject);
  });
}
function wait(ms) { return new Promise(r => setTimeout(r, ms)); }
function run(cmd, args, opts = {}) {
  const r = spawnSync(cmd, args, { encoding: 'utf8', ...opts });
  if (r.status !== 0) throw new Error(`${path.basename(cmd)} failed: ${r.stderr || r.stdout}`);
  return r.stdout;
}
async function waitPg(port, socketDir) {
  for (let i = 0; i < 80; i++) {
    const r = spawnSync(path.join(pgBin, 'psql'), ['-h', socketDir, '-p', String(port), '-U', 'postgres', '-d', 'postgres', '-Atc', 'select 1'], { encoding: 'utf8' });
    if (r.status === 0) return;
    await wait(250);
  }
  throw new Error('PostgreSQL did not become ready');
}
function processSnapshot(pid) {
  const out = spawnSync('ps', ['-p', String(pid), '-o', 'lstart=,command='], { encoding: 'utf8' }).stdout || '';
  const line = out.trim();
  const m = line.match(/^(.{24})\s+(.*)$/);
  return m ? { start: m[1].trim(), command: m[2] } : null;
}
function cleanupStale(userData) {
  const pidFile = path.join(userData, 'sidecar.pid');
  const metaFile = path.join(userData, 'sidecar.meta');
  try {
    if (fs.existsSync(pidFile)) {
      const pid = parseInt(fs.readFileSync(pidFile, 'utf8'), 10);
      let metaRaw = null;
      try { metaRaw = fs.readFileSync(metaFile, 'utf8'); } catch (e) { metaRaw = null; }
      const decision = decideSidecar({ pidFile: String(pid), metaFile: metaRaw, expectedSidecar: sidecar, snapshot: processSnapshot(pid) });
      log('cleanup decision=' + decision.action + ' reason=' + decision.reason + ' pid=' + pid);
      if (decision.action === 'stop') { try { process.kill(pid, 'SIGTERM'); } catch (e) {} }
      fs.unlinkSync(pidFile);
      try { fs.unlinkSync(metaFile); } catch (e) {}
    }
  } catch (e) { log('cleanup sidecar ' + e); }
  const pgData = path.join(userData, 'pgsql');
  if (fs.existsSync(path.join(pgData, 'postmaster.pid'))) {
    try { spawnSync(path.join(pgBin, 'pg_ctl'), ['-D', pgData, 'stop', '-m', 'fast'], { encoding: 'utf8' }); } catch (e) {}
  }
}
async function startPg(userData) {
  pgData = path.join(userData, 'pgsql');
  const sock = path.join(userData, 'pgsql-sock');
  fs.mkdirSync(sock, { recursive: true });
  fs.mkdirSync(path.join(userData, 'logs'), { recursive: true });
  if (!fs.existsSync(path.join(pgData, 'PG_VERSION'))) {
    fs.mkdirSync(pgData, { recursive: true });
    run(path.join(pgBin, 'initdb'), ['-D', pgData, '-A', pgAuth.auth, '-U', 'postgres', '--no-locale', '--encoding=UTF8']);
  }
  log('D0_ENV=' + pgAuth.profile + ' PG_AUTH=' + pgAuth.auth + (pgAuth.prototype ? ' PROTOTYPE_ONLY' : ''));
  pgPort = await freePort();
  run(path.join(pgBin, 'pg_ctl'), ['-D', pgData, '-o', `-p ${pgPort} -k ${sock} -h 127.0.0.1`, '-l', path.join(userData, 'logs', 'postgres.log'), 'start']);
  await waitPg(pgPort, sock);
  const db = spawnSync(path.join(pgBin, 'psql'), ['-h', sock, '-p', String(pgPort), '-U', 'postgres', '-d', 'postgres', '-Atc', "select 1 from pg_database where datname='unsheltered'"], { encoding: 'utf8' });
  if (!db.stdout.trim()) run(path.join(pgBin, 'createdb'), ['-h', sock, '-p', String(pgPort), '-U', 'postgres', 'unsheltered']);
  return { data: pgData, sock, port: pgPort };
}
function stopPg() {
  if (!pgData) return;
  try { spawnSync(path.join(pgBin, 'pg_ctl'), ['-D', pgData, 'stop', '-m', 'fast'], { encoding: 'utf8' }); } catch (e) { /* report via logs */ }
  pgData = null;
}
function startSidecar(userData, pg, password) {
  if (!fs.existsSync(sidecar)) throw new Error('sidecar binary missing: ' + sidecar);
  const env = {
    ...process.env,
    UNSHELTERED_D0_ROOT: userData,
    UNSHELTERED_D0_RUNTIME: runtime,
    POSTGRES_SOCKET_DIR: pg.sock,
    POSTGRES_PORT: String(pg.port),
    POSTGRES_DB: 'unsheltered',
    POSTGRES_USER: 'postgres',
    UNSHELTERED_PROJECTS_DIR: path.join(userData, 'projects'),
    UNSHELTERED_STORAGE_DIR: path.join(userData, 'storage'),
    UNSHELTERED_AUTH_FILE: path.join(userData, 'auth', 'users.json'),
    D0_AUTH_PASSWORD: password,
    D0_HTTP_PORT: String(httpPort),
    UNSHELTERED_ALLOW_REAL_PROVIDER: '0',
  };
  const sidecarToken = crypto.randomBytes(16).toString('hex');
  env.UNSHELTERED_D0_SIDECAR_INSTANCE = sidecarToken;
  sidecarProc = spawn(sidecar, ['--d0-instance', sidecarToken], { env, stdio: ['ignore', 'pipe', 'pipe'] });
  fs.writeFileSync(path.join(userData, 'sidecar.pid'), String(sidecarProc.pid), { mode: 0o600 });
  const snap = processSnapshot(sidecarProc.pid);
  fs.writeFileSync(path.join(userData, 'sidecar.meta'), JSON.stringify({ pid: sidecarProc.pid, start: snap && snap.start, exe: sidecar, token: sidecarToken }), { mode: 0o600 });
  sidecarProc.stdout.on('data', d => fs.appendFileSync(path.join(userData, 'logs', 'sidecar.log'), d));
  sidecarProc.stderr.on('data', d => fs.appendFileSync(path.join(userData, 'logs', 'sidecar.log'), d));
  sidecarProc.on('exit', (code, signal) => {
    sidecarProc = null;
    try { fs.unlinkSync(path.join(userData, 'sidecar.pid')); fs.unlinkSync(path.join(userData, 'sidecar.meta')); } catch (e) {}
    if (!quitting && ready) {
      log('sidecar exited unexpectedly code=' + code + ' signal=' + signal);
      ready = false;
      log('fatal: sidecar exited; quitting without restart');
      app.quit();
    }
  });
}
async function waitHttp() {
  for (let i = 0; i < 120; i++) {
    try {
      const r = await fetch(baseUrl + '/api/ready', { headers: { Authorization: authHeader } });
      if (r.ok) return;
    } catch (e) { /* retry */ }
    await wait(250);
  }
  throw new Error('sidecar did not become ready');
}
async function boot() {
  const userData = app.getPath('userData');
  const logs = path.join(userData, 'logs'); fs.mkdirSync(logs, { recursive: true });
  cleanupStale(userData);
  const port = await freePort();
  const pg = await startPg(userData);
  httpPort = port;
  baseUrl = `http://127.0.0.1:${port}`;
  const authDir = path.join(userData, 'auth');
  fs.mkdirSync(authDir, { recursive: true });
  const passwordFile = path.join(authDir, 'password');
  let password;
  if (fs.existsSync(passwordFile)) {
    password = fs.readFileSync(passwordFile, 'utf8').trim();
  } else {
    password = crypto.randomBytes(24).toString('base64url');
    fs.writeFileSync(passwordFile, password, { mode: 0o600 });
    fs.chmodSync(passwordFile, 0o600);
  }
  authHeader = 'Basic ' + Buffer.from('desktop:' + password).toString('base64');
  session.defaultSession.webRequest.onBeforeSendHeaders((details, cb) => {
    if (details.url.startsWith(baseUrl + '/')) details.requestHeaders['Authorization'] = authHeader;
    cb({ requestHeaders: details.requestHeaders });
  });
  startSidecar(userData, pg, password);
  await waitHttp();
  ready = true;
  healthTimer = setInterval(async () => {
    try {
      const r = await fetch(baseUrl + '/api/ready', { headers: { Authorization: authHeader } });
      if (!r.ok) throw new Error('not ready');
    } catch (e) {
      log('health monitor failed ' + e);
      clearInterval(healthTimer); healthTimer = null;
      if (!quitting && ready) {
        ready = false;
        log('fatal: database unavailable; quitting without reinitializing');
        app.quit();
      }
    }
  }, 5000);
  mainWindow = new BrowserWindow({
    width: 1440, height: 960, minWidth: 1100, minHeight: 720,
    show: false, title: 'UNSHELTERED',
    webPreferences: { contextIsolation: true, nodeIntegration: false, sandbox: true, preload: path.join(__dirname, 'preload.js') },
  });
  mainWindow.once('ready-to-show', () => mainWindow.show());
  await mainWindow.loadURL(baseUrl + '/');
  mainWindow.on('closed', () => { mainWindow = null; });
  mainWindow.webContents.setWindowOpenHandler(({ url }) => {
    if (url.startsWith(baseUrl)) return { action: 'allow' };
    require('electron').shell.openExternal(url);
    return { action: 'deny' };
  });
}
function shutdown() {
  if (quitting) return; quitting = true;
  if (healthTimer) { clearInterval(healthTimer); healthTimer = null; }
  try { if (sidecarProc) sidecarProc.kill('SIGTERM'); } catch (e) {}
  // Give the sidecar a bounded window to stop claiming tasks and close its DB before PG stops.
  const deadline = Date.now() + 15000;
  while (sidecarProc && Date.now() < deadline) {
    try { require('child_process').execFileSync('sleep', ['0.2']); } catch (e) {}
  }
  stopPg();
}
const gotLock = app.requestSingleInstanceLock();
if (!gotLock) { log('single-instance lock false'); app.quit(); } else { log('single-instance lock true'); }
app.on('second-instance', () => { if (mainWindow) { if (mainWindow.isMinimized()) mainWindow.restore(); mainWindow.focus(); } });
if (process.env.UNSHELTERED_D0_DATA) app.setPath('userData', process.env.UNSHELTERED_D0_DATA);
if (gotLock) {
  app.whenReady().then(async () => {
    try { log('boot start'); await boot(); log('boot ready'); }
    catch (e) { log('boot failed ' + (e && e.stack || e)); dialog.showErrorBox('UNSHELTERED D0 startup failed', String(e)); app.quit(); }
  });
}
app.on('window-all-closed', () => { shutdown(); app.quit(); });
app.on('before-quit', shutdown);
