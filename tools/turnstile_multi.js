#!/usr/bin/env node
// turnstile_multi.js — ambil token Cloudflare Turnstile untuk banyak akun sekaligus.
// Pemakaian: node tools/turnstile_multi.js --jobs-file FILE [--timeout 45] [--concurrency 2]
//
// jobs-file (JSON array, mode 600):
//   [{"alias":"aku","state":"/.../state_form.json","out":"/.../tokens_live.txt","append":false}]
//
// Satu browser Chromium headed, satu context per akun (storageState sendiri).
// Stdout: satu baris JSON per akun {"alias","ok","count","elapsed","error"}.
// Token TIDAK pernah dicetak; hanya ditulis ke file `out` (mode 600).
// Mode headless tidak menghasilkan token di target ini; butuh display (X/WSLg).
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
  } catch (_) {}
  return undefined;
}

const args = { jobsFile: '', timeout: 45, concurrency: 2 };
const argv = process.argv.slice(2);
for (let i = 0; i < argv.length; i++) {
  const a = argv[i];
  if (a === '--jobs-file') args.jobsFile = argv[++i];
  else if (a === '--timeout') args.timeout = Number(argv[++i]);
  else if (a === '--concurrency') args.concurrency = Math.max(1, Number(argv[++i]));
  else if (a === '--help' || a === '-h') {
    console.log('pemakaian: node tools/turnstile_multi.js --jobs-file FILE [--timeout 45] [--concurrency 2]');
    process.exit(0);
  }
}
if (!args.jobsFile) { console.error('ERR: --jobs-file wajib'); process.exit(2); }
let jobs;
try { jobs = JSON.parse(fs.readFileSync(args.jobsFile, 'utf8')); }
catch (e) { console.error('ERR: gagal baca jobs-file:', e.message); process.exit(2); }
if (!Array.isArray(jobs)) { console.error('ERR: jobs-file harus array'); process.exit(2); }

const CHROME = findChromium();
const PAGE_URL = 'https://form.undip.ac.id/makanansehat/pendaftaran';
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
const shortUrl = (u) => String(u).split('?')[0].slice(0, 100);

function emitResult(obj) { console.log(JSON.stringify(obj)); }

async function getOneToken(browser, job) {
  const ctx = await browser.newContext({
    storageState: job.state,
    viewport: { width: 1366, height: 900 },
    locale: 'id-ID', timezoneId: 'Asia/Jakarta',
  });
  try {
    await ctx.addInitScript(() => {
      Object.defineProperty(navigator, 'webdriver', { get: () => undefined });
    });
    const page = await ctx.newPage();
    const t0 = Date.now();
    await page.goto(PAGE_URL, { waitUntil: 'domcontentloaded', timeout: 60000 });
    const url = page.url();
    if (!url.startsWith('https://form.undip.ac.id/') || /\/sso\/|\/auth\/user\/login/.test(url)) {
      throw new Error('sesi tidak valid: ' + shortUrl(url));
    }
    const widget = page.locator('.cf-turnstile').first();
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
    await ctx.storageState({ path: job.state }).catch(() => {});
    try { fs.chmodSync(job.state, 0o600); } catch (_) {}
    if (!tok) throw new Error('timeout ' + args.timeout + 's');
    return { tok, elapsed: (Date.now() - t0) / 1000 };
  } finally {
    await ctx.close().catch(() => {});
  }
}

async function runJob(browser, job) {
  const alias = String(job.alias || '?');
  const count = Math.max(1, Number(job.count || 1));
  const t0 = Date.now();
  const tokens = [];
  let error = '';
  try {
    if (!job.state || !fs.existsSync(job.state)) throw new Error('state_form.json tidak ada');
    for (let i = 0; i < count; i++) {
      try {
        const r = await getOneToken(browser, job);
        tokens.push(r.tok);
        console.error(`[${alias}] token ${i + 1}/${count} OK len=${r.tok.length} ${r.elapsed.toFixed(1)}s`);
        if (i + 1 < count) await sleep(400);
      } catch (e) {
        error = String(e && e.message ? e.message : e).slice(0, 160);
        console.error(`[${alias}] token ${i + 1}/${count} GAGAL: ${error}`);
        break;
      }
    }
    if (tokens.length) {
      fs.mkdirSync(path.dirname(job.out), { recursive: true });
      const data = tokens.join('\n') + '\n';
      if (job.append) fs.appendFileSync(job.out, data, { mode: 0o600 });
      else fs.writeFileSync(job.out, data, { mode: 0o600 });
      try { fs.chmodSync(job.out, 0o600); } catch (_) {}
    } else if (!error) {
      error = 'token kosong';
    }
  } catch (e) {
    error = String(e && e.message ? e.message : e).slice(0, 160);
  }
  emitResult({
    alias, ok: tokens.length > 0, count: tokens.length,
    elapsed: Number(((Date.now() - t0) / 1000).toFixed(2)), error,
  });
  return tokens.length > 0;
}

(async () => {
  const valid = jobs.filter((j) => {
    if (!j || !j.alias || !j.state || !j.out) {
      emitResult({ alias: (j && j.alias) || '?', ok: false, count: 0, elapsed: 0, error: 'job tidak lengkap' });
      return false;
    }
    return true;
  });
  if (!valid.length) process.exit(1);
  const existing = valid.filter((j) => fs.existsSync(j.state));
  for (const j of valid) {
    if (!fs.existsSync(j.state)) {
      emitResult({ alias: j.alias, ok: false, count: 0, elapsed: 0, error: 'state_form.json tidak ada' });
    }
  }
  if (!existing.length) process.exit(1);

  const { chromium } = loadPlaywright();
  const browser = await chromium.launch({
    executablePath: CHROME, headless: false,
    args: ['--no-sandbox', '--disable-dev-shm-usage', '--disable-blink-features=AutomationControlled'],
  });
  let idx = 0;
  let anyOk = false;
  const workers = [];
  for (let w = 0; w < Math.min(args.concurrency, existing.length); w++) {
    workers.push((async () => {
      while (idx < existing.length) {
        const job = existing[idx++];
        // eslint-disable-next-line no-await-in-loop
        if (await runJob(browser, job)) anyOk = true;
      }
    })());
  }
  await Promise.all(workers);
  await Promise.race([browser.close(), sleep(5000)]).catch(() => {});
  process.exit(anyOk ? 0 : 1);
})().catch((e) => {
  console.error('ERR', String(e && e.message ? e.message : e));
  process.exit(1);
});
