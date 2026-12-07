#!/usr/bin/env node
'use strict';
/*
 * Local screenshot diff, no external service.
 * Usage:
 *   node tests/visual/compare.js <baseline-dir> <current-dir> [threshold]
 * Both directories must have the same relative PNG names.
 */
const fs = require('fs');
const path = require('path');
const { PNG } = require(path.join(__dirname, '..', '..', 'desktop', 'node_modules', 'pngjs'));
const pixelmatchModule = require(path.join(__dirname, '..', '..', 'desktop', 'node_modules', 'pixelmatch'));
const pixelmatch = pixelmatchModule.default || pixelmatchModule;
const a = path.resolve(process.argv[2] || '');
const b = path.resolve(process.argv[3] || '');
const threshold = Number(process.argv[4] || 0.1);
if (!fs.existsSync(a) || !fs.existsSync(b)) throw new Error('baseline/current directory missing');
function walk(root, rel = '') {
  const out = [];
  for (const ent of fs.readdirSync(path.join(root, rel), { withFileTypes: true })) {
    const r = path.join(rel, ent.name);
    if (ent.isDirectory()) out.push(...walk(root, r));
    else if (ent.name.endsWith('.png')) out.push(r);
  }
  return out;
}
const files = walk(a);
const missing = files.filter((f) => !fs.existsSync(path.join(b, f)));
const extra = walk(b).filter((f) => !files.includes(f));
let changed = 0;
const outDir = path.join(__dirname, 'diffs');
fs.mkdirSync(outDir, { recursive: true });
for (const f of files) {
  if (!fs.existsSync(path.join(b, f))) continue;
  const p1 = PNG.sync.read(fs.readFileSync(path.join(a, f)));
  const p2 = PNG.sync.read(fs.readFileSync(path.join(b, f)));
  if (p1.width !== p2.width || p1.height !== p2.height) {
    console.log(`DIMENSION ${f}: ${p1.width}x${p1.height} -> ${p2.width}x${p2.height}`);
    changed++; continue;
  }
  const diff = new PNG({ width: p1.width, height: p1.height });
  const n = pixelmatch(p1.data, p2.data, diff.data, p1.width, p1.height, { threshold });
  if (n > 0) {
    const out = path.join(outDir, f.replace(/[\/]/g, '__'));
    fs.writeFileSync(out, PNG.sync.write(diff));
    console.log(`DIFF ${f}: ${n}px -> ${out}`);
    changed++;
  }
}
console.log(JSON.stringify({ files: files.length, missing, extra, changed }, null, 2));
process.exitCode = changed || missing.length ? 1 : 0;
