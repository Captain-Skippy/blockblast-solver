// End-to-end check for the standalone HTML, with the browser offline.
// Use the optional Playwright setup in media/README.md.
const assert = require('node:assert/strict');
const path = require('node:path');
const { pathToFileURL } = require('node:url');
const { chromium } = require('playwright-core');
const replay = require('../docs/data/replay.json');
const { pieces } = require('../docs/data/pieces.json');
const moments = require('../docs/data/moments.json');
const screenshots = require('./screens/expected.json');

async function check(page) {
  const errors = [];
  page.on('pageerror', (err) => errors.push(err.message));
  page.on('request', (req) => {
    if (/^https?:/.test(req.url())) errors.push('Unexpected network request');
  });
  page.setDefaultTimeout(15000);
  await page.goto(pathToFileURL(path.resolve(process.argv[2])).href);
  await page.waitForSelector('canvas#matrix');
  await page.waitForFunction(() => document.getElementById('scrub').hasAttribute('aria-valuetext'));
  assert.equal(await page.inputValue('#clip'), moments[0].id);
  assert.equal(await page.isVisible('#watchLive'), false);
  assert.equal(await page.locator('.kinetic [href="#live"], #follow').count(), 0);
  assert.equal(await page.locator('video, #filmLink').count(), 0);
  await page.click('#bigClear');
  await page.waitForSelector('#capture[open] img');
  assert.match(await page.innerText('#capture p'), /1,199,043,070/);
  await page.keyboard.press('Escape');
  await page.evaluate(() => {location.hash = 'live';});
  await page.waitForFunction(() => location.hash === '#home');
  await page.waitForSelector('#datedLead');
  await page.waitForSelector('#riseLine[d]');
  assert.match(await page.innerText('#datedLead'), /1\.2 million/);
  assert.doesNotMatch(await page.innerText('.mast'), /solver/i);
  assert.ok((await page.locator('#dayScreen').boundingBox()).y < (await page.locator('#matrix').boundingBox()).y);
  assert.ok(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth));
  const milestones = page.locator('.axis button');
  assert.equal(await milestones.count(), 4);
  for (const [i, label] of ['Nov 10','Nov 24','Dec 10','Dec 27'].entries()) {
    const button = milestones.nth(i);
    await button.evaluate(b => b.click());
    assert.equal(await button.getAttribute('aria-pressed'), 'true');
    assert.equal(await page.locator('.axis [aria-pressed="true"]').count(), 1);
    assert.ok((await page.innerText('#riseRead')).startsWith(label + ' · '));
  }
  await page.locator('#riseSeek').press('Home');
  assert.match(await page.innerText('#riseRead'), /Nov 10 · ≈/);
  await page.locator('#riseSeek').press('ArrowRight');
  assert.match(await page.innerText('#riseRead'), /Nov 11/);
  await page.locator('#riseSeek').press('End');
  assert.match(await page.innerText('#riseRead'), /Dec 27 · 615\.41T/);
  await page.click('#playDays');
  await page.waitForFunction(() => document.getElementById('dayScreen').dataset.day==='1110');
  await page.click('#playDays');
  await page.click('#openScreen');
  await page.waitForSelector('#capture[open]');
  await page.keyboard.press('Escape');
  await page.click('.axis button:last-child');
  await page.click('.mast .check-link');
  const verifier = page.frameLocator('#verify');
  for (const view of [page, verifier]) {
    const links = await view.locator('.credit a').evaluateAll(els => els.map(el => el.href));
    assert.ok(links.includes('https://x.com/cj_horning'));
    assert.ok(links.includes('https://x.com/cj_horning/status/2136709113262620964'));
  }
  await verifier.locator('#tamper:enabled').waitFor();
  await verifier.getByText('All three checks pass.',{exact:true}).waitFor({state:'attached'});
  await verifier.locator('#tamper').click();
  assert.match(await verifier.locator('#verdict').innerText(), /changed log fails/);
  await verifier.locator('#tamper').click();
  assert.equal(await verifier.locator('#verdict').innerText(), 'All three checks pass.');
  await verifier.locator('.wordmark').click();
  await page.click('#decision summary');
  await page.click('.in-log');
  assert.equal(await verifier.locator('#seek').inputValue(), '8254');
  await verifier.locator('.wordmark').click();
  await page.click('#decision summary');
  await page.waitForSelector('#verify',{state:'hidden'});
  assert.equal(await page.isVisible('#home'), true);
  const mast = () => page.locator('.mast, .wordmark, .mast nav').evaluateAll(
    els => els.map(el => [el.innerText, el.offsetLeft, el.offsetTop, el.offsetWidth, el.offsetHeight]));
  const homeMast = await mast();
  assert.equal(await page.locator('.calendar, #months').count(), 0);
  assert.match(await page.innerText('.relay'), /12 weeks/i);
  assert.match(await page.innerText('.relay'), /over 300 tasks/);
  assert.deepEqual(await page.locator('.relay .pair').evaluateAll(pairs => pairs.map(pair => pair.children.length)), [2, 2]);
  assert.equal(await page.locator('.relay-map').evaluate(el => getComputedStyle(el.querySelector('p'), '::before').animationName), 'none');
  assert.match(await page.innerText('.kinetic'), /Redrawn from the phone’s move log/);
  assert.doesNotMatch(await page.innerText('#home'), /first 50 combined/);
  assert.equal(await page.locator('.backstory, #home [href="#clear"]').count(), 0);
  assert.deepEqual(await page.locator('.mast nav a').evaluateAll(els => els.map(a => a.hash)), ['#home', '#verify', '#code']);
  assert.equal(await page.locator('#report, a[href="#report"], a[href$=".pdf"]').count(), 0);
  await page.click('#home [href="#code"]');
  await page.waitForSelector('#code');
  assert.equal(await page.getAttribute('.mast [aria-current]', 'href'), '#code');
  assert.deepEqual(await mast(), homeMast);
  // An old screenshot bookmark should still open the same image.
  await page.evaluate(() => { location.hash = 'clear'; });
  await page.waitForSelector('#photo[open]');
  assert.match(await page.innerText('#photoDate'), /Dec 9/);
  assert.equal(await page.isVisible('#watchAfter'), false);
  assert.equal(await page.getAttribute('#saveProof', 'download'), 'Game-51-Dec-9.png');
  await page.locator('#zoom img').evaluate(img => img.decode());
  assert.equal(await page.evaluate(() => document.querySelector('#zoom img').naturalWidth), 1080);
  await page.click('#closePhoto');
  await page.waitForFunction(() => location.hash === '#home');
  await page.click('.score-strip');
  assert.match(await page.innerText('#photoDate'), /Dec 24/);
  assert.equal(await page.evaluate(() => document.querySelector('#zoom img').src === document.querySelector('#game51Proof').src), true);
  assert.equal(await page.isVisible('#photo[open]'), true);
  await page.keyboard.press('Escape');
  assert.equal(await page.isVisible('#home'), true);

  // The phone image leads into the matching board, independent of the
  // highlight, speed, motion preference or scrub position on entry.
  for (let attempt = 0; attempt < 2; attempt++) {
    if (attempt) await page.emulateMedia({ reducedMotion: 'no-preference' });
    await page.click('#slow');
    await page.click('#step');
    await page.click('.score-strip');
    await page.locator('#zoom img').evaluate(img => img.decode());
    // Capture the first frame synchronously, before the opening hold expires.
    const initialBoard = await page.evaluate(() => {
      document.querySelector('#watchAfter').click();
      const art = document.querySelector('#matrix').getContext('2d');
      const pixels = art.getImageData(0, 0, 1080, 1080).data;
      let board = 0n;
      for (let i = 0; i < 64; i++) {
        const offset = 4 * ((115 + 120 * (i >> 3)) * 1080 + 120 + 120 * (i % 8));
        if (Math.max(...pixels.slice(offset, offset + 3)) > 170) board |= 1n << BigInt(i);
      }
      return board.toString();
    });
    assert.equal(initialBoard, String(replay[0].board));
    assert.equal(await page.isVisible('#photo[open]'), false);
    assert.equal(await page.inputValue('#clip'), 'replay');
    assert.equal(await page.getAttribute('#scrub', 'max'), String(replay.length * 3));
    assert.equal(await page.inputValue('#scrub'), '1');
    assert.equal(await page.innerText('#slow'), '1×');
    assert.equal(await page.getAttribute('#play','aria-label'), 'Pause replay');
    assert.equal(await page.locator('#solveTray').evaluate(link => link.hash), '#position/1');
    assert.ok(await page.evaluate(() => {
      const rect = document.getElementById('matrix').getBoundingClientRect();
      return rect.top >= 0 && rect.bottom <= innerHeight;
    }));
    await page.click('#play');
  }
  await page.emulateMedia({ reducedMotion: 'reduce' });
  for (const moment of moments) {
    await page.selectOption('#clip', moment.id);
    await page.waitForFunction((label) => document.querySelector('#replayNote').textContent===label, moment.caption);
    assert.equal(await page.getAttribute('#scrub','max'), String(moment.trays.length*3));
    await page.click('#solveTray');
    await page.waitForSelector('#solverMoves strong');
    assert.equal(await page.isVisible('#dropzone'), false);
    assert.equal(await page.isVisible('#solveAgain'), false);
    assert.match(await page.innerText('#solverMoves'), /Piece/);
    assert.equal(await page.inputValue('#comboInput'), String(moment.trays[0].combo0));
    await page.click('.wordmark');
    await page.waitForSelector('#home');
  }
  await page.selectOption('#clip', 'replay');
  await page.waitForFunction(() => document.querySelector('#scrub').max==='54');
  assert.equal(await page.innerText('#slow'), '1×');
  assert.equal(await page.getAttribute('#slow', 'aria-pressed'), 'false');
  await page.click('#slow');
  assert.equal(await page.innerText('#slow'), '0.2×');
  assert.equal(await page.getAttribute('#slow', 'aria-pressed'), 'true');
  await page.click('#slow');
  assert.equal(await page.innerText('#slow'), '1×');
  assert.equal(await page.getAttribute('#play', 'aria-label'), 'Play replay');
  // Sample either side of each down event with a deterministic animation clock.
  const times = replay.flatMap((tray) => tray.downMs);
  for (const stretch of [1, 5]) {
    const trace = await page.evaluate(({times, stretch}) => {
      const request = window.requestAnimationFrame, cancel = window.cancelAnimationFrame;
      const slider = document.querySelector('#scrub');
      let frame;
      try {
        window.requestAnimationFrame = (fn) => { frame = fn; return 1; };
        window.cancelAnimationFrame = () => { frame = null; };
        slider.value = '1';
        slider.dispatchEvent(new Event('input'));
        if (stretch === 5) document.getElementById('slow').click();
        document.getElementById('play').click();
        frame(0);
        const results = [];
        for (const start of times.slice(1)) {
          for (const offset of [-1, 1]) {
            frame((start + offset) * stretch);
            results.push(Number(slider.value));
          }
        }
        document.getElementById('play').click();
        if (stretch === 5) document.getElementById('slow').click();
        return results;
      } finally {
        window.requestAnimationFrame = request;
        window.cancelAnimationFrame = cancel;
      }
    }, {times, stretch});
    assert.deepEqual(trace, times.slice(1).flatMap((_, i) => [i + 1, i + 2]));
  }
  const board = () =>
    page
      .locator('#solverBoard .cell')
      .evaluateAll((cells) => cells.map((c) => (c.getAttribute('aria-pressed') === 'true' ? '#' : '.')).join(''));
  const rows = (value) =>
    Array.from({ length: 64 }, (_, i) => (BigInt(value) & (1n << BigInt(i)) ? '#' : '.')).join('');

  // Each link on the home replay must give the logged placements, independent of CPU speed.
  for (const [index, tray] of replay.entries()) {
    await page.locator('#scrub').evaluate((slider, i) => {
      slider.value = String(3 * i + 1);
      slider.dispatchEvent(new Event('input'));
    }, index);
    if (tray.menuBeforeMoves) {
      await page.click('#step');
      await page.click('#step');
      assert.match(await page.innerText('#replayNote'), /Reopened Classic/);
    }
    await page.click('#solveTray');
    await page.waitForSelector('#solverMoves strong');
    assert.equal(await page.isVisible('#dropzone'), false);
    assert.equal(await page.isVisible('#solveAgain'), false);
    assert.equal(await board(), rows(tray.board));
    if (tray.menuBeforeMoves) assert.match(await page.innerText('#solverMoves'), /Reopened Classic/);
    assert.equal(await page.inputValue('#comboInput'), String(tray.combo0));
    const moves = await page.locator('#solverMoves strong').allTextContents();
    assert.deepEqual(
      moves,
      tray.plan.map(([slot, x, y]) => 'Piece ' + 'ABC'[slot] + ' → Row ' + (y + 1) + ', Col ' + (x + 1)),
    );
    await page.getByRole('button', { name: 'After', exact: true }).click();
    if (index + 1 < replay.length) assert.equal(await board(), rows(replay[index + 1].board));
    await page.click('.wordmark');
    await page.waitForSelector('#home');
  }
  assert.equal(page.workers().length, 0);
  await page.evaluate(() => (location.hash = 'solver'));
  await page.click('#solveAgain');
  await page.waitForFunction(() => document.querySelector('#solverStatus').textContent.startsWith('Solved in'));
  assert.equal(await page.locator('#solverMoves .move-item').count(), 3);
  await page.click('#presetExample');
  await page.waitForSelector('#solverMoves .move-item');

  for (const [name, expected] of Object.entries(screenshots)) {
    await page.setInputFiles('#shotInput', path.join(__dirname, 'screens', name + '.png'));
    await page.waitForSelector('#dropzone[data-shot="ok"]');
    assert.equal(await board(), expected.board.join(''), name);
    const ids = await page
      .locator('#trayRow .slotSelect')
      .evaluateAll((els) => els.map((e) => Number(e.getAttribute('aria-label').split('piece ')[1])));
    assert.deepEqual(
      ids.map((id) => pieces.find((p) => p.id === id)?.shape),
      expected.pieces,
      name,
    );
  }

  await page.click('.mast a[href="#code"]');
  await page.waitForSelector('#code');
  assert.deepEqual(await mast(), homeMast);
  assert.equal(await page.getAttribute('#profileLink', 'href'), 'https://github.com/Captain-Skippy');
  assert.equal(await page.getAttribute('#sourceLink', 'href'), 'https://github.com/Captain-Skippy/blockblast-solver');
  assert.equal(await page.locator('a[href="#game50"], a[href="#solver"]').count(), 0);
  await page.click('#code a[href="#score"]');
  await page.waitForSelector('#photo[open]');
  await page.keyboard.press('Escape');
  assert.equal(await page.isVisible('#code'), true);
  for (const old of ['report', 'story', 'game50', 'history', 'telemetry']) {
    await page.evaluate(hash => { location.hash = hash; }, old);
    await page.waitForFunction(() => location.hash === '#home');
    assert.equal(await page.isVisible('#home'), true);
    assert.equal(await page.getAttribute('.mast [aria-current]', 'href'), '#home');
  }
  await page.setViewportSize({ width: 1440, height: 900 });
  await page.click('#home [href="#code"]');
  await page.waitForSelector('#code');
  assert.ok(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth));
  await page.click('.mast a[href="#home"]');
  await page.waitForSelector('#home');
  assert.ok(await page.isVisible('#riseLine'));
  assert.deepEqual(errors, []);
}

async function checkSharedClear(browser) {
  const url = pathToFileURL(path.resolve(process.argv[2])).href + '#moment-double';
  for (const javaScriptEnabled of [false, true]) {
    const page = await browser.newPage({
      javaScriptEnabled, offline: true, reducedMotion: 'reduce',
      viewport: { width: 393, height: 576 },
    });
    await page.goto(url);
    assert.ok(await page.isVisible('#sixLead'));
    assert.ok(!await page.isVisible('#datedLead'));
    if (javaScriptEnabled) {
      await page.waitForSelector('#matrix');
      assert.equal(await page.inputValue('#clip'), 'moment-double');
      assert.equal(await page.inputValue('#scrub'), '3');
      for (const n of ['9', '3']) {
        await page.click('[data-move="' + n + '"]');
        assert.equal(await page.inputValue('#scrub'), n);
        assert.match(await page.getAttribute('#scrub', 'aria-valuetext'), /clears 6 lines/);
      }
    } else {
      assert.ok(!await page.isVisible('#clip'));
      assert.ok(!await page.isVisible('#matrix'));
    }
    const board = await page.locator(javaScriptEnabled ? '#matrix' : '.still svg').boundingBox();
    assert.ok(board.width > 200 && board.y >= 0 && board.y + board.width <= 576);
    await page.click('nav [href="#home"]');
    await page.waitForSelector('#datedLead');
    assert.ok(!await page.isVisible('#sixLead'));
    await page.close();
  }
}

// Simulate the optional HTTPS deployment with local files only.
async function checkLive(browser) {
  const root = 'https://project.test/';
  const page = await browser.newPage({ viewport: {width: 320, height: 640}, reducedMotion: 'reduce' });
  page.setDefaultTimeout(10000);
  const fs = require('node:fs');
  const site = path.resolve(__dirname, '../docs');
  const home = fs.readFileSync(path.join(site,'index.html'), 'utf8')
    .replace('data-feed=""','data-feed="./feed.json"').replace('data-screen=""','data-screen="./current.png"');
  const now = (require('../docs/data/days.json').at(-1).t + 60) * 1000;
  await page.clock.setFixedTime(now);
  let moving = true;
  await page.route('**/*', route => {
    const url = new URL(route.request().url());
    if (url.protocol === 'blob:') return route.continue();
    if (url.origin + '/' !== root) return route.abort();
    if (url.pathname === '/') return route.fulfill({contentType:'text/html',body:home});
    if (url.pathname === '/current.png') {
      assert.equal(route.request().headers()['x-phone-screen'], 'refresh');
      return route.fulfill({path:path.join(site,'media/days/1227.png'),headers:{
        'X-Screen-Time':String(now/1000), 'X-Screen-Score':'615413473617916'
      }});
    }
    if (url.pathname === '/feed.json') {
      return route.fulfill({ json: {
        sampledMs:now, score:616000000000000, scoreMs:now, startMs:now-11000,
        lastMs:moving ? now-500 : now-60000, trays:replay.slice(0,5), traysPerMinute:28,
      } });
    }
    return route.fulfill({path:path.join(site,url.pathname)});
  });
  await page.goto(root);
  await page.waitForSelector('#liveAction.ready');
  assert.equal(await page.getAttribute('.run-links a','href'), 'https://x.com/cj_horning');
  assert.ok(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth));
  await page.waitForSelector('#dayScreen[data-day^="screen-"]');
  assert.equal(await page.innerText('#riseRead'),'Now · 616.00T');
  await page.click('#openScreen');
  assert.match(await page.innerText('#capture p'),/615,413,473,617,916 points/);
  await page.click('#capture button');
  await page.click('.axis button:first-child');
  await page.waitForSelector('#dayScreen[data-day="1110"]');
  await page.click('.axis button:last-child');
  await page.waitForSelector('#dayScreen[data-day^="screen-"]');
  assert.equal(await page.locator('a[href="#live"]').count(), 1);
  assert.equal(await page.innerText('#runScore'), '616.00 trillion');
  assert.ok(await page.locator('#watchLive').evaluate(el => el.getBoundingClientRect().bottom < innerHeight));
  await page.click('#watchLive');
  await page.waitForSelector('#mirrorState.fresh');
  await page.waitForSelector('#matrix');
  assert.ok(!await page.isVisible('#clip'));
  assert.match(await page.innerText('#phoneLead .save-delay'), /root access/);
  moving = false;
  await page.click('nav [href="#home"]');
  await page.waitForSelector('#liveAction:not(.ready) #watchLive');
  assert.match(await page.innerText('#liveStamp'), /Waiting for moves/);
  assert.equal(await page.innerText('#riseRead'),'Latest · 616.00T');
  assert.equal(await page.innerText('#runScore'), '616.00 trillion');
  await page.close();
}

// The public route uses a browser event stream. Simulate its lifecycle
// without opening any network connection to the real relay.
async function checkStream(browser) {
  const root = 'https://captain-skippy.github.io/blockblast-solver/';
  const site = path.resolve(__dirname, '../docs');
  const page = await browser.newPage({viewport:{width:393,height:640}, reducedMotion:'reduce'});
  page.setDefaultTimeout(9000);
  const now = (require('../docs/data/days.json').at(-1).t + 60) * 1000;
  await page.clock.setFixedTime(now);
  await page.addInitScript(() => {
    window.EventSource = class {
      constructor(url) { window.events = this; this.url = url; }
      close() { this.closed = true; }
    };
  });
  await page.route('**/*', r => {
    const url = r.request().url();
    if (!url.startsWith(root)) return r.abort();
    return r.fulfill({path:path.join(site,url.slice(root.length).split('?')[0] || 'index.html')});
  });
  const send = () => page.evaluate(frame => window.events.onmessage({data:JSON.stringify(frame)}),{
    sampledMs:now, serverMs:now, score:616000000000000, scoreMs:now, startMs:now-11000,
    lastMs:now-500,trays:replay.slice(0,5),traysPerMinute:28
  });
  await page.goto(root+'#live');
  await page.waitForFunction(() => window.events?.onmessage != null);
  assert.ok(await page.evaluate(()=>window.events.url.endsWith('/events')));
  await send();
  await page.waitForSelector('#mirrorState.fresh');
  await page.waitForSelector('#matrix');
  await page.evaluate(()=>window.dispatchEvent(new Event('offline')));
  assert.ok(await page.evaluate(()=>window.events.closed));
  assert.ok(await page.isVisible('#offlineScreen'));
  assert.ok(!await page.isVisible('#matrix'));
  assert.ok(!await page.isVisible('#mirrorState.fresh'));
  await page.evaluate(()=>window.dispatchEvent(new Event('online')));
  await send();
  await page.waitForSelector('#matrix');
  assert.ok(!await page.isVisible('#offlineScreen'));
  await page.close();
}

async function main() {
  assert(process.argv[2], 'Pass the path to a file built by tools/standalone.py.');
  const browser = await chromium.launch({ executablePath: process.env.CHROME_BIN });
  try {
    const page = await browser.newPage({
      offline: true,
      viewport: { width: 390, height: 844 },
      reducedMotion: 'reduce',
    });
    await checkLive(browser);
    await checkStream(browser);
    await checkSharedClear(browser);
    await check(page);
    console.log('Project and Code navigation, legacy links, offline replays, solver, screenshots and chart passed.');
  } finally {
    await browser.close();
  }
}
main().catch((err) => {
  console.error(err);
  process.exitCode = 1;
});
