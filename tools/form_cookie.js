#!/usr/bin/env node
// form_cookie.js — login otomatis SSO UNDIP -> form.undip.ac.id (form_app_session).
// Tanpa salin cookie manual: kredensial dari env SSO_EMAIL / SSO_PASSWORD.
//
// Pemakaian:
//   source "$DIPSMBG_STATE_DIR/creds.env"   # default ~/.local/state/dipsmbg/creds.env
//   node tools/form_cookie.js [--out "$DIPSMBG_STATE_DIR/state_form.json"]
//        [--cookie-file "$DIPSMBG_STATE_DIR/cookie_line.txt"] [--headed]
//   # cetak baris cookie ke stdout (hati-hati log terminal):
//   node tools/form_cookie.js --print-cookie --cookie-file ''
//
// Output:
//   - storageState Playwright (default: $DIPSMBG_STATE_DIR/state_form.json, mode 0600)
//   - satu baris cookie form "form_app_session=...; TS...=..." (mode 0600)
// State dir default: ~/.local/state/dipsmbg (override via env DIPSMBG_STATE_DIR).
// Tidak mencetak kredensial maupun nilai cookie kecuali --print-cookie.

'use strict';

const fs = require('fs');
const os = require('os');
const path = require('path');

function loadPlaywright() {
  const candidates = [
    'playwright',
    process.env.PLAYWRIGHT_MODULE,
    path.join(os.homedir(), '.config/opencode/mcp-servers/node_modules/playwright'),
  ].filter(Boolean);
  for (const c of candidates) {
    try { return require(c); } catch (_) { /* coba berikutnya */ }
  }
  throw new Error('modul playwright tidak ditemukan; set PLAYWRIGHT_MODULE atau NODE_PATH');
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

function parseArgs(argv) {
  const state = stateDir();
  const args = {
    out: path.join(state, 'state_form.json'),
    cookieFile: path.join(state, 'cookie_line.txt'),
    headed: false,
    printCookie: false,
  };
  for (let i = 0; i < argv.length; i++) {
    const a = argv[i];
    if (a === '--out') args.out = argv[++i];
    else if (a === '--cookie-file') args.cookieFile = argv[++i];
    else if (a === '--headed') args.headed = true;
    else if (a === '--print-cookie') args.printCookie = true;
    else if (a === '--help' || a === '-h') {
      console.log('pemakaian: node tools/form_cookie.js [--out FILE] [--cookie-file FILE] [--headed] [--print-cookie]');
      process.exit(0);
    } else {
      console.error('argumen tidak dikenal:', a);
      process.exit(2);
    }
  }
  return args;
}

const args = parseArgs(process.argv.slice(2));
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
const short = (u) => String(u).split('?')[0];
const bodyText = async (page) =>
  (await page.locator('body').innerText().catch(() => '')).replace(/\s+/g, ' ').slice(0, 200);

function log(...parts) { console.log(...parts); }

async function formCookies(ctx) {
  // Semua cookie yang domainnya form.undip.ac.id (form_app_session + TS...).
  const all = await ctx.cookies('https://form.undip.ac.id');
  const out = {};
  for (const c of all) {
    if (String(c.domain || '').replace(/^\./, '') === 'form.undip.ac.id' && c.name) {
      out[c.name] = c.value;
    }
  }
  return out;
}

async function hasFormSession(page, ctx) {
  const ck = await formCookies(ctx);
  if (!ck.form_app_session) return false;
  await page.goto('https://form.undip.ac.id/makanansehat/pendaftaran', {
    waitUntil: 'domcontentloaded', timeout: 60000,
  }).catch(() => {});
  await sleep(800);
  const u = page.url();
  return u.startsWith('https://form.undip.ac.id/') && !/\/sso\/|\/auth\/user\/login/.test(u);
}

async function waitStep(page, timeoutMs) {
  const deadline = Date.now() + timeoutMs;
  const fields = [
    // Password dicek duluan: halaman "Masukkan sandi" Microsoft tetap menampilkan
    // email (readonly) di sebelah field password.
    ['password', 'input[name="passwd"], input[type="password"]'],
    ['email', 'input[name="loginfmt"], input[type="email"]'],
  ];
  while (Date.now() < deadline) {
    for (const [kind, sel] of fields) {
      const loc = page.locator(sel).first();
      if (await loc.count().catch(() => 0) && await loc.isVisible().catch(() => false)) {
        return { kind, loc };
      }
    }
    const u = page.url();
    // Sudah mendarat di halaman SSO atau Form tanpa input Microsoft.
    if (u.startsWith('https://sso.undip.ac.id/pages/') || u.startsWith('https://form.undip.ac.id/')) {
      return null;
    }
    await sleep(300);
  }
  return null;
}

async function closeBrowser(browser) {
  try { await Promise.race([browser.close(), sleep(4000)]); } catch (_) {}
}

async function main() {
  const { chromium } = loadPlaywright();
  const email = process.env.SSO_EMAIL || '';
  const password = process.env.SSO_PASSWORD || '';
  const stateExists = fs.existsSync(args.out);
  const browser = await chromium.launch({
    executablePath: findChromium(),
    headless: !args.headed,
    args: ['--no-sandbox', '--disable-dev-shm-usage'],
  });
  const ctx = await browser.newContext({
    storageState: stateExists ? args.out : undefined,
    userAgent: 'Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36',
    viewport: { width: 1280, height: 900 },
    locale: 'id-ID',
  });
  const page = await ctx.newPage();
  let ok = false;
  let stage = 'cek sesi lama';
  try {
    // 1) Coba sesi form lama dulu.
    if (stateExists && await hasFormSession(page, ctx)) {
      log('sesi form masih valid; tidak perlu login ulang.');
      ok = true;
    } else {
      // 2) Login SSO penuh (identity SSO -> Microsoft -> kembali ke SSO).
      log('sesi form tidak valid; mulai login SSO ...');
      stage = 'buka halaman login SSO';
      await page.goto('https://sso.undip.ac.id/', {
        waitUntil: 'domcontentloaded', timeout: 60000,
      });
      const idInput = page.locator('#identity').first();
      await idInput.waitFor({ state: 'visible', timeout: 8000 }).catch(() => {});
      if (await idInput.count() && await idInput.isVisible().catch(() => false)) {
        if (!email) throw new Error('SSO_EMAIL belum diset.');
        stage = 'submit identity SSO';
        await idInput.fill(email);
        await Promise.all([
          page.waitForNavigation({ waitUntil: 'domcontentloaded', timeout: 60000 }).catch(() => {}),
          page.locator('form.form-horizontal button[type="submit"]').click(),
        ]);
        await sleep(1200);
      }

      // Microsoft step 1: email/password (poll; transisi SSO -> Microsoft bisa lambat).
      stage = 'tunggu halaman Microsoft';
      let step = await waitStep(page, 15000);
      if (step && step.kind === 'email') {
        if (!email) throw new Error('SSO_EMAIL belum diset.');
        stage = 'Microsoft: submit email';
        const v = await step.loc.inputValue().catch(() => '');
        if (!v) await step.loc.fill(email);
        await Promise.all([
          page.waitForNavigation({ waitUntil: 'domcontentloaded', timeout: 60000 }).catch(() => {}),
          page.locator('#idSIButton9').first().click().catch(() => step.loc.press('Enter')),
        ]);
        await sleep(2000);
        step = await waitStep(page, 15000);
      }
      // Microsoft step 2: password.
      if (step && step.kind === 'password') {
        if (!password) throw new Error('SSO_PASSWORD belum diset (Microsoft minta password).');
        stage = 'Microsoft: submit password';
        await step.loc.fill(password);
        await Promise.all([
          page.waitForNavigation({ waitUntil: 'domcontentloaded', timeout: 60000 }).catch(() => {}),
          page.locator('#idSIButton9').first().click().catch(() => step.loc.press('Enter')),
        ]);
        await sleep(2500);
      }
      // Error kredensial Microsoft.
      const errBox = page.locator('#usernameError, #passwordError, #errorMessage').first();
      if (await errBox.count() && await errBox.isVisible().catch(() => false)) {
        let msg = '';
        try { msg = (await errBox.innerText()).replace(/\s+/g, ' ').slice(0, 160); } catch (_) {}
        if (email) msg = msg.replace(email, '[email]');
        throw new Error('Microsoft login error: ' + msg);
      }
      // Stay signed in / consent / permission.
      stage = 'Microsoft: stay signed in / consent';
      for (let i = 0; i < 8; i++) {
        if (!page.url().includes('login.microsoftonline.com')) break;
        const t = await bodyText(page);
        if (/Stay signed in|Tetap masuk|sign in to stay|Konsen|Consent|izin|permission/i.test(t)) {
          const btn = page.locator(
            '#idSIButton9, button:has-text("Accept"), button:has-text("Terima"), input[type="submit"], button[type="submit"]'
          ).first();
          if (await btn.count() && await btn.isVisible().catch(() => false)) {
            await Promise.all([
              page.waitForNavigation({ waitUntil: 'domcontentloaded', timeout: 60000 }).catch(() => {}),
              btn.click().catch(() => {}),
            ]);
            await sleep(2000);
            continue;
          }
        }
        await sleep(1200);
      }
      for (let i = 0; i < 25; i++) {
        if (!page.url().includes('login.microsoftonline.com')) break;
        await sleep(1000);
      }
      if (page.url().includes('login.microsoftonline.com')) {
        throw new Error('masih tertahan di Microsoft OAuth: ' + short(page.url()));
      }

      // 3) Masuk form.undip.ac.id lewat SSO bridge.
      stage = 'buka SSO bridge Form';
      const t = Buffer.from(String(Math.floor(Date.now() / 1000))).toString('base64');
      await page.goto('https://form.undip.ac.id/sso/auth?t=' + encodeURIComponent(t), {
        waitUntil: 'domcontentloaded', timeout: 60000,
      });
      for (let i = 0; i < 15; i++) {
        const u = page.url();
        if (u.startsWith('https://form.undip.ac.id/') && !/\/sso\/|\/auth\/user\/login/.test(u)) break;
        await sleep(1200);
      }
      stage = 'cek sesi form';
      let ck = await formCookies(ctx);
      if (!ck.form_app_session) {
        await page.goto('https://form.undip.ac.id/makanansehat/pendaftaran', {
          waitUntil: 'domcontentloaded', timeout: 60000,
        }).catch(() => {});
        await sleep(1500);
        ck = await formCookies(ctx);
      }
      if (!ck.form_app_session) {
        throw new Error('cookie form_app_session tidak muncul: ' + short(page.url()));
      }
      ok = true;
    }

    // 4) Simpan state + cookie line (hanya cookie host form).
    stage = 'simpan state/cookie';
    const ck = await formCookies(ctx);
    if (!ck.form_app_session) throw new Error('cookie form_app_session tidak ditemukan.');
    fs.mkdirSync(path.dirname(args.out), { recursive: true });
    await ctx.storageState({ path: args.out });
    try { fs.chmodSync(args.out, 0o600); } catch (_) {}

    let line = '';
    if (args.cookieFile) {
      line = Object.entries(ck).map(([k, v]) => `${k}=${v}`).join('; ');
      fs.mkdirSync(path.dirname(args.cookieFile), { recursive: true });
      fs.writeFileSync(args.cookieFile, line + '\n', { mode: 0o600 });
      try { fs.chmodSync(args.cookieFile, 0o600); } catch (_) {}
    }
    const names = Object.keys(ck).sort().join(', ');
    log(`OK: cookie form (${names}) tersimpan; state -> ${args.out}`
        + (args.cookieFile ? `; cookie line -> ${args.cookieFile}` : ''));
    if (args.printCookie) console.log(line || Object.entries(ck).map(([k, v]) => `${k}=${v}`).join('; '));
    log(`hasil: ${ok ? 'sesi valid' : 'gagal'}`);
  } catch (err) {
    let msg = String(err && err.message ? err.message : err).split('\n')[0];
    if (email) msg = msg.replace(email, '[email]');
    console.error(`GAGAL [${stage}]:`, msg);
    await closeBrowser(browser);
    process.exit(1);
  }
  await closeBrowser(browser);
}

main().catch((err) => {
  let msg = String(err && err.message ? err.message : err).split('\n')[0];
  if (process.env.SSO_EMAIL) msg = msg.replace(process.env.SSO_EMAIL, '[email]');
  console.error('GAGAL:', msg);
  process.exit(1);
});
