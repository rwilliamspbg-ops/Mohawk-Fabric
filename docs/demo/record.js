'use strict';

/**
 * Record the 1440x900 demo deck with Playwright.
 *
 * Prerequisites (separate terminals or a running stack):
 *   - mock worker, control plane, Gateway, and GUI proxy on the ports used by
 *     docs/demo/transcript.txt (defaults: 18081, 18080, 18000, 18011)
 *   - GATEWAY_API_KEY / DEMO_API_KEY matching the Gateway
 *
 * This script starts the static deck server on :18020, records the three
 * sections (setup hold, live run, live use), and writes a .webm under
 * docs/demo/.capture/. Encode it with `npm run encode` (or the ffmpeg commands
 * in README.md) to produce the MP4/GIF shipped in the repo.
 */

const { chromium } = require('playwright');
const { spawn } = require('child_process');
const fs = require('fs');
const path = require('path');
const { execFileSync } = require('child_process');

const PORT = Number(process.env.DEMO_PORT || 18020);
const BASE = `http://127.0.0.1:${PORT}`;
const API_KEY = process.env.DEMO_API_KEY || process.env.GATEWAY_API_KEY;
const OUT_DIR = path.join(__dirname, '.capture');

if (!API_KEY) {
  console.error('Set DEMO_API_KEY (or GATEWAY_API_KEY) to the demo Gateway key first.');
  process.exit(1);
}

function waitForServer(timeoutMs = 10000) {
  const deadline = Date.now() + timeoutMs;
  return new Promise((resolve, reject) => {
    const tick = () => {
      fetch(BASE + '/').then((res) => {
        if (res.ok) resolve();
        else if (Date.now() < deadline) setTimeout(tick, 100);
        else reject(new Error(`deck server did not start on ${BASE}`));
      }).catch(() => {
        if (Date.now() < deadline) setTimeout(tick, 100);
        else reject(new Error(`deck server did not start on ${BASE}`));
      });
    };
    tick();
  });
}

async function main() {
  fs.rmSync(OUT_DIR, { recursive: true, force: true });
  fs.mkdirSync(OUT_DIR, { recursive: true });

  const server = spawn(process.execPath, [path.join(__dirname, 'server.js')], {
    env: { ...process.env, PORT: String(PORT), GATEWAY_API_KEY: API_KEY },
    stdio: ['ignore', 'pipe', 'pipe']
  });
  server.stdout.on('data', (b) => process.stdout.write(`[deck] ${b}`));
  server.stderr.on('data', (b) => process.stderr.write(`[deck] ${b}`));

  try {
    await waitForServer();

    const browser = await chromium.launch({ headless: true });
    const context = await browser.newContext({
      viewport: { width: 1440, height: 900 },
      recordVideo: { dir: OUT_DIR, size: { width: 1440, height: 900 } }
    });
    await context.addInitScript((key) => {
      sessionStorage.setItem('mohawk-gui-key-v1', key);
    }, API_KEY);

    const page = await context.newPage();
    await page.goto(BASE + '/', { waitUntil: 'networkidle' });
    await page.waitForFunction(() => {
      const status = document.querySelector('#gw-status');
      const term = document.querySelector('#terminal');
      return status && status.textContent === 'live' && term && term.innerText.length > 1000;
    }, null, { timeout: 15000 });

    // 1 · Setup: hold the live setup view.
    await page.waitForTimeout(10000);

    // 2 · Run: full-screen live operator dashboard.
    await page.click('[data-view="run"]');
    await page.waitForFunction(() => {
      const frame = document.querySelector('#gui-frame');
      return frame && frame.dataset.ready === '1';
    }, null, { timeout: 15000 });
    await page.waitForTimeout(16000);

    // 3 · Use: send a real chat completion through the Gateway.
    await page.click('[data-view="use"]');
    await page.fill('#prompt', 'How do I use Mohawk Fabric from a script?');
    await page.click('#send');
    await page.waitForFunction(() => {
      const status = document.querySelector('#http-status');
      const response = document.querySelector('#response');
      return status && status.textContent.includes('200') &&
        response && response.innerText.includes('mock-worker echo');
    }, null, { timeout: 15000 });
    await page.waitForTimeout(16000);

    const video = page.video();
    await browser.close();

    let videoPath;
    if (video && typeof video.path === 'function') {
      videoPath = await video.path();
    } else {
      const files = fs.readdirSync(OUT_DIR).filter((f) => f.endsWith('.webm')).sort();
      if (!files.length) throw new Error('Playwright did not produce a .webm');
      videoPath = path.join(OUT_DIR, files[files.length - 1]);
    }
    console.log(`VIDEO=${videoPath}`);
    try {
      const seconds = execFileSync('ffprobe', [
        '-v', 'error', '-show_entries', 'format=duration',
        '-of', 'default=nw=1:nk=1', videoPath
      ], { encoding: 'utf8' }).trim();
      console.log(`DURATION_SECONDS=${seconds}`);
    } catch {
      console.log('DURATION_SECONDS=unknown (ffprobe not available)');
    }
  } finally {
    server.kill('SIGTERM');
  }
}

main().catch((err) => {
  console.error(err);
  process.exit(1);
});