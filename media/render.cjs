// Pipe a sequence of PNGs to FFmpeg. See media/README.md for the full command.
const { once } = require('node:events');
const fs = require('node:fs');
const path = require('node:path');
const { chromium } = require('playwright-core');

async function film() {
  const root = path.join(__dirname, '..', 'docs');
  const read = (file) => fs.readFileSync(path.join(root, file));
  const data = (key) => JSON.parse(read('data/' + key + '.json'));
  const replay = data('replay');
  const font = read('fonts/geist.woff2').toString('base64');
  const fps = 60;
  const full = process.argv.includes('--full');
  const browser = await chromium.launch({
    executablePath: process.env.CHROME_BIN,
    args: ['--disable-gpu', '--disable-background-networking'],
  });
  try {
    const page = await browser.newPage({ offline: true });
    await page.setContent(
      `<style>@font-face{font-family:Geist;src:url(data:font/woff2;base64,${font}) format("woff2");font-weight:100 900;}</style><canvas width="1080" height="1350"></canvas>`,
    );
    await page.addScriptTag({
      content: read('replay.js')
        .toString()
        .replace(/^export /gm, ''),
    });
    await page.addScriptTag({ path: path.join(__dirname, 'film.js') });
    await page.evaluate((opt) => startFilm(opt), {
      trays: replay,
      moments: data('moments'),
      full,
      pieces: data('pieces').pieces,
      live: data('live'),
      games: data('games').games,
    });
    let last;
    for (let i = 0; i < (full ? 32 : 14) * fps; i++) {
      // Hold the final frame for reading.
      if (full || i < 12.06 * fps)
        last = Buffer.from(await page.evaluate((t) => window.frame(t), i / fps), 'base64');
      if (!process.stdout.write(last)) await once(process.stdout, 'drain');
    }
  } finally {
    await browser.close();
  }
}
if (process.stdout.isTTY) {
  console.error('Pipe this program to FFmpeg. See media/README.md.');
  process.exitCode = 1;
} else
  film().catch((e) => {
    console.error(e);
    process.exitCode = 1;
  });
