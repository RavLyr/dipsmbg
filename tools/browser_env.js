#!/usr/bin/env node
// browser_env.js — satu sumber pencarian Playwright + Chromium untuk semua skrip JS.
// Dipakai form_cookie.js, turnstile_get.js, turnstile_multi.js, dan tools/check_env.py
// (via `node tools/browser_env.js --json`).
//
// Urutan resolusi Playwright: 'playwright' (node_modules lokal) -> PLAYWRIGHT_MODULE
// -> fallback ~/.config/opencode/mcp-servers/node_modules/playwright.
// Urutan Chromium: CHROME_BIN -> cache Playwright ~/.cache/ms-playwright/chromium-*
// -> binary sistem (/usr/bin/chromium, chromium-browser, google-chrome).
'use strict';

const fs = require('fs');
const os = require('os');
const path = require('path');

function playwrightCandidates() {
  return [
    { spec: 'playwright', source: 'node_modules' },
    { spec: process.env.PLAYWRIGHT_MODULE, source: 'PLAYWRIGHT_MODULE' },
    {
      spec: path.join(os.homedir(), '.config/opencode/mcp-servers/node_modules/playwright'),
      source: 'fallback-opencode',
    },
  ].filter((c) => c.spec);
}

function resolvePlaywright() {
  const errors = [];
  for (const cand of playwrightCandidates()) {
    try {
      const mod = require(cand.spec);
      let resolved = cand.spec;
      try {
        resolved = require.resolve(cand.spec);
      } catch (_) { /* path spesifik mungkin tidak resolve; pakai spec */ }
      return { ok: true, module: mod, spec: cand.spec, resolved, source: cand.source };
    } catch (exc) {
      errors.push(`${cand.source}: ${exc.message}`);
    }
  }
  return { ok: false, error: errors.join('; ') };
}

function loadPlaywright() {
  const found = resolvePlaywright();
  if (found.ok) return found.module;
  throw new Error('modul playwright tidak ditemukan; jalankan: npm install (atau set PLAYWRIGHT_MODULE)');
}

function findChromiumInfo() {
  const env = (process.env.CHROME_BIN || '').trim();
  if (env && fs.existsSync(env)) return { path: env, source: 'CHROME_BIN' };
  const root = path.join(os.homedir(), '.cache/ms-playwright');
  try {
    const dirs = fs.readdirSync(root).filter((d) => d.startsWith('chromium-')).sort().reverse();
    for (const d of dirs) {
      for (const rel of ['chrome-linux64/chrome', 'chrome-linux/chrome']) {
        const p = path.join(root, d, rel);
        if (fs.existsSync(p)) return { path: p, source: 'ms-playwright' };
      }
    }
  } catch (_) { /* biarkan fallback sistem */ }
  for (const p of ['/usr/bin/chromium', '/usr/bin/chromium-browser', '/usr/bin/google-chrome']) {
    if (fs.existsSync(p)) return { path: p, source: 'system' };
  }
  return { path: undefined, source: null };
}

function findChromium() {
  return findChromiumInfo().path;
}

function describeEnv() {
  const pw = resolvePlaywright();
  const chrome = findChromiumInfo();
  return {
    playwright: pw.ok
      ? { ok: true, resolved: pw.resolved, spec: pw.spec, source: pw.source }
      : { ok: false, error: pw.error || 'tidak ditemukan' },
    chromium: { ok: Boolean(chrome.path), path: chrome.path || null, source: chrome.source },
  };
}

module.exports = { loadPlaywright, resolvePlaywright, findChromium, findChromiumInfo, describeEnv };

if (require.main === module) {
  const args = process.argv.slice(2);
  if (args.includes('--help') || args.includes('-h')) {
    console.log('pemakaian: node tools/browser_env.js [--json]');
    console.log('mencetak JSON status modul playwright + binary chromium.');
    process.exit(0);
  }
  const info = describeEnv();
  console.log(JSON.stringify(info));
  process.exit(info.playwright.ok && info.chromium.ok ? 0 : 1);
}
