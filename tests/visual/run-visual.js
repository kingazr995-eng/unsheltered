#!/usr/bin/env node
'use strict';
/*
 * Real Electron visual capture.
 *
 * Run:
 *   cd desktop && node ../tests/visual/run-visual.js
 *
 * It copies the isolated D0 visual fixture, launches the packaged Electron app,
 * captures key routes at three desktop sizes in Light and Dark, and fails on
 * uncaught page errors or Electron startup failure.
 *
 * This is development tooling only; it is not part of the packaged app.
 */
const fs = require('fs');
const path = require('path');
const os = require('os');
const { _electron: electron } = require(path.join(__dirname, '..', '..', 'desktop', 'node_modules', 'playwright'));

const ROOT = path.resolve(__dirname, '..', '..');
const APP = path.join(ROOT, 'desktop/dist/mac-arm64/UNSHELTERED.app/Contents/MacOS/UNSHELTERED');
const FIXTURE = process.env.UNSHELTERED_VISUAL_FIXTURE || '/tmp/d0-final';
const OUT = path.join(__dirname, 'screenshots');
const SIZES = [[1440, 900], [1600, 1000], [1920, 1080]];
const ROUTES = [
  ['home', '/'],
  ['project', '/p/2022-2025-1efe2768'],
  ['sources', '/p/2022-2025-1efe2768/sources'],
  ['review', '/p/2022-2025-1efe2768/review'],
  ['graph', '/p/2022-2025-1efe2768/graph'],
  ['reports', '/p/2022-2025-1efe2768/reports'],
  ['tasks', '/tasks'],
];

function copyFixture() {
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), 'unsheltered-visual-'));
  // The D0 fixture may contain a stale postmaster.pid; the copied instance must start clean.
  for (const name of ['pgsql', 'projects', 'storage', 'auth']) {
    const src = path.join(FIXTURE, name);
    if (fs.existsSync(src)) fs.cpSync(src, path.join(dir, name), { recursive: true });
  }
  fs.chmodSync(path.join(dir, 'pgsql'), 0o700);
  const stalePid = path.join(dir, 'pgsql', 'postmaster.pid');
  if (fs.existsSync(stalePid)) fs.unlinkSync(stalePid);
  const password = path.join(FIXTURE, 'auth', 'password');
  if (fs.existsSync(password)) fs.copyFileSync(password, path.join(dir, 'auth', 'password'));
  return dir;
}

async function main() {
  if (!fs.existsSync(APP)) throw new Error('packaged app missing: ' + APP);
  const hasFixture = fs.existsSync(FIXTURE);
  fs.mkdirSync(OUT, { recursive: true });
  const data = hasFixture ? copyFixture() : fs.mkdtempSync(path.join(os.tmpdir(), 'unsheltered-visual-empty-'));
  const env = { ...process.env, UNSHELTERED_D0_DATA: data, UNSHELTERED_D0_LOG: path.join(data, 'visual-electron.log') };
  delete env.ELECTRON_RUN_AS_NODE;
  const app = await electron.launch({ executablePath: APP, env, args: [] });
  const page = await app.firstWindow({ timeout: 45000 });
  const errors = [];
  page.on('pageerror', (e) => errors.push('pageerror: ' + e.message));
  page.on('response', (r) => { if (r.status() >= 400) errors.push(`http ${r.status()}: ${r.url()}`); });
  page.on('console', (m) => { if (m.type() === 'error') errors.push('console: ' + m.text()); });
  await page.waitForLoadState('domcontentloaded');
  await page.waitForTimeout(1500);
  const manifest = [];
  const routes = hasFixture ? ROUTES : [['home', '/'], ['search', '/search'], ['settings', '/settings'], ['tasks', '/tasks']];
  for (const [w, h] of SIZES) {
    await app.evaluate(({ BrowserWindow }, size) => {
      const win = BrowserWindow.getAllWindows()[0];
      win.setContentSize(size.w, size.h);
    }, { w, h });
    await page.setViewportSize({ width: w, height: h }).catch(() => {});
    for (const theme of ['light', 'dark']) {
      await page.evaluate((t) => { localStorage.setItem('unsheltered.theme', t); document.documentElement.setAttribute('data-theme', t); }, theme);
      await page.waitForTimeout(150);
      for (const [name, route] of routes) {
        const url = new URL(route, page.url()).toString();
        await page.goto(url, { waitUntil: 'domcontentloaded', timeout: 30000 }).catch((e) => errors.push(`${name}@${w}: ${e.message}`));
        await page.waitForTimeout(900);
        await page.evaluate(() => window.scrollTo(0, 0)).catch(() => {});
        await page.waitForTimeout(100);
        const dir = path.join(OUT, `${w}x${h}`, theme);
        fs.mkdirSync(dir, { recursive: true });
        const file = path.join(dir, name + '.png');
        await page.screenshot({ path: file, fullPage: false });
        manifest.push({ size: `${w}x${h}`, theme, route, name, file: path.relative(ROOT, file) });
      }
    }
  }
  fs.writeFileSync(path.join(OUT, 'manifest.json'), JSON.stringify({ app: APP, fixture: hasFixture ? data : 'empty', manifest, errors }, null, 2));
  await app.close().catch(() => {});
  if (errors.length) {
    console.error('visual capture completed with errors:');
    for (const e of errors) console.error(' - ' + e);
    process.exitCode = 1;
  } else {
    console.log(`captured ${manifest.length} screenshots into ${OUT}`);
  }
}
main().catch((e) => { console.error(e.stack || e); process.exit(1); });
