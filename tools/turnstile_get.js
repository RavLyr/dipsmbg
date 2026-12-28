#!/usr/bin/env node
// turnstile_get.js — ambil token Cloudflare Turnstile form.undip.ac.id via Chromium headed.
// Pemakaian: node tools/turnstile_get.js [--out FILE] [--timeout 45] [--state STATE] [--count N] [--headless]
//
// Penting: widget `.cf-turnstile` harus ter-render dan ter-scroll masuk viewport; mode
// headless tidak menghasilkan token di target ini. Butuh display (desktop/X/WSLg).
// Default file memakai state dir: ~/.local/state/dipsmbg (override DIPSMBG_STATE_DIR).
'use strict';
const fs = require('fs');
const os = require('os');
const path = require('path');

function loadPlaywright() {
  const cands = ['playwright', process.env.PLAYWRIGHT_MODULE,
    path.join(os.homedir(), '.config/opencode/mcp-servers/node_modules/playwright')];
  for (const c of cands) { if (!c) continue; try { return require(c); } catch (_) {} }
  throw new Error('modul playwright tidak ditemukan; jalankan: npm install');
}

function stateDir() {
  const raw = (process.env.DIPSMBG_STATE_DIR || '').trim();
  if (raw) return raw.replace(/^~(?=$|\/)/, os.homedir());
  const xdg = (process.env.XDG_STATE_HOME || '').trim();
  return path.join(xdg || path.join(os.homedir(), '.local', 'state'), 'dipsmbg');
}

function findChromium() {
  if (process.env.CHROME_BIN && fs.existsSync(process.env.CHROME_BIN)) return process.env.CHROME_BIN;
  const root = path.join(os.homedir(), '.cache/ms-playwright');
  try {
    const dirs = fs.readdirSync(root).filter((d) => d.startsWith('chromium-')).sort().reverse();
    for (const d of dirs) {
      for (const rel of ['chrome-linux64/chrome', 'chrome-linux/chrome']) {
        const p = path.join(root, d, rel);
        if (fs.existsSync(p)) return p;
      }
    }
  } catch (_) { /* biarkan playwright cari sendiri */ }
  return undefined;
}

const state = stateDir();
const args = {
  out: path.join(state, 'turnstile_token.txt'),
  timeout: 45, state: path.join(state, 'state_form.json'),
  count: 1, headless: false,
};
const argv = process.argv.slice(2);
for (let i = 0; i < argv.length; i++) {
  const a = argv[i];
  if (a === '--out') args.out = argv[++i];
  else if (a === '--timeout') args.timeout = Number(argv[++i]);
  else if (a === '--state') args.state = argv[++i];
  else if (a === '--count') args.count = Number(argv[++i]);
  else if (a === '--headless') args.headless = true;
  else if (a === '--help' || a === '-h') {
    console.log('pemakaian: node tools/turnstile_get.js [--out FILE] [--timeout 45] [--state FILE] [--count N] [--headless]');
    process.exit(0);
  }
}
const CHROME = findChromium();
const PAGE_URL = 'https://form.undip.ac.id/makanansehat/pendaftaran';
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));

async function getToken(browser, idx) {
  const ctx = await browser.newContext({
    storageState: fs.existsSync(args.state) ? args.state : undefined,
    viewport: { width: 1366, height: 900 },
    locale: 'id-ID', timezoneId: 'Asia/Jakarta',
  });
  await ctx.addInitScript(() => {
    Object.defineProperty(navigator, 'webdriver', { get: () => undefined });
  });
  const page = await ctx.newPage();
  const t0 = Date.now();
  await page.goto(PAGE_URL, { waitUntil: 'domcontentloaded', timeout: 60000 });
  const widget = page.locator('.cf-turnstile').first();
  // tunggu widget ter-layout (height > 0) baru scroll ke viewport
  for (let i = 0; i < 40; i++) {
    const h = await widget.evaluate((el) => el.getBoundingClientRect().height, { timeout: 500 }).catch(() => 0);
    if (h > 0) break;
    await sleep(250);
  }
  await widget.scrollIntoViewIfNeeded().catch(() => {});
  let tok = '';
  let clicked = false;
  while (Date.now() - t0 < args.timeout * 1000) {
    tok = await page.evaluate(() => {
      const el = document.querySelector('[name="cf-turnstile-response"]');
      return el ? el.value : '';
    }).catch(() => '');
    if (tok) break;
    if (!clicked && Date.now() - t0 > 7000) {
      // coba klik checkbox di frame Turnstile jika ada
      clicked = true;
      for (const f of page.frames()) {
        if (!/challenges\.cloudflare\.com/.test(f.url())) continue;
        for (const sel of ['input[type="checkbox"]', 'label', '#challenge-stage', 'body']) {
          const el = f.locator(sel).first();
          if (await el.count().catch(() => 0)) {
            await el.click({ timeout: 1000, force: true }).catch(() => {});
            break;
          }
        }
      }
    }
    await sleep(150);
  }
  const elapsed = ((Date.now() - t0) / 1000).toFixed(1);
  // simpan cookie cf / storage state agar run berikutnya lebih cepat
  await ctx.storageState({ path: args.state }).catch(() => {});
  await ctx.close().catch(() => {});
  return { tok, elapsed, idx };
}

(async () => {
  const { chromium } = loadPlaywright();
  const browser = await chromium.launch({
    executablePath: CHROME, headless: args.headless,
    args: ['--no-sandbox', '--disable-dev-shm-usage', '--disable-blink-features=AutomationControlled',
           ],
  });
  const tokens = [];
  const tasks = [];
  for (let i = 0; i < args.count; i++) tasks.push(getToken(browser, i));
  for (const r of await Promise.all(tasks)) {
    if (r.tok) { tokens.push(r.tok); console.log(`token[${r.idx}] OK len=${r.tok.length} ${r.elapsed}s`); }
    else console.log(`token[${r.idx}] GAGAL ${r.elapsed}s`);
  }
  await browser.close().catch(() => {});
  if (!tokens.length) { console.error('GAGAL: tidak ada token'); process.exit(1); }
  fs.writeFileSync(args.out, tokens.join('\n') + '\n', { mode: 0o600 });
  try { fs.chmodSync(args.out, 0o600); } catch (_) {}
  console.log('tersimpan ->', args.out, `(${tokens.length} token)`);
})().catch((e) => { console.error('ERR', e.message); process.exit(1); });
