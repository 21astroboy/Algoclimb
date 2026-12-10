// Deterministic UI fixture for the live question card. No VPS, private bank or real class.
const { chromium } = require('playwright');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const root = path.resolve(__dirname, '..');
(async () => {
  const browser = await chromium.launch({
    executablePath: process.env.CHROME_PATH || undefined,
    channel: process.env.SCREENSHOT_BROWSER || undefined,
  });
  try {
    const p = await browser.newPage({ viewport: { width: 1440, height: 1200 } });
    const errors = [];
    p.on('pageerror', (e) => errors.push(e.message));
    // The teacher socket is replaced by a recorder so the real message handlers run.
    await p.addInitScript(() => {
      window.__sockets = [];
      window.WebSocket = class {
        static OPEN = 1;
        constructor(url) {
          this.url = url;
          this.readyState = 1;
          this.sent = [];
          window.__sockets.push(this);
          setTimeout(() => this.onopen?.());
        }
        send(data) {
          this.sent.push(JSON.parse(data));
        }
        close() {
          this.readyState = 3;
        }
      };
    });
    await p.route('https://live.test/**', async (route) => {
      const pathname = new URL(route.request().url()).pathname;
      if (pathname.startsWith('/api/workspace')) {
        const data = pathname.endsWith('/me')
          ? {
              id: 'demo',
              role: 'admin',
              name: 'Demo Teacher',
              email: 'demo@example.org',
              sections: ['graphs'],
              subject: 'Graphs',
            }
          : pathname.endsWith('/catalog')
            ? { sections: { graphs: 'Graphs' }, tasks: [] }
            : [];
        return route.fulfill({ json: data });
      }
      const file = pathname === '/workspace' ? 'workspace.html' : pathname.slice(1);
      if (
        ![
          'workspace.html',
          'workspace.js',
          'workspace.css',
          'interactions.css',
          'site-footer.js',
          'i18n.js',
          'locales/ru.json',
        ].includes(file)
      )
        return route.fulfill({ status: 404, body: '' });
      return route.fulfill({
        contentType: file.endsWith('.js')
          ? 'text/javascript'
          : file.endsWith('.css')
            ? 'text/css'
            : 'text/html',
        body: fs.readFileSync(path.join(root, 'frontend', file), 'utf8'),
      });
    });
    await p.goto('https://live.test/workspace');
    await p.getByRole('heading', { name: 'Welcome, Demo Teacher' }).waitFor();
    await p.evaluate(() => openRoom('demo-room'));

    // The server clock is an hour ahead of the browser: the timer must follow the server.
    const SKEW = 3600000;
    const push = (patch = {}, count = 60, offlineEvery = 13) =>
      p.evaluate(
        ({ patch, count, offlineEvery, SKEW }) => {
          const people = Array.from({ length: count }, (_, i) => ({
            nick: 'Student ' + (i + 1),
            rank: i + 1,
            correct: 3,
            score: 300 - i,
            connected: offlineEvery ? i % offlineEvery !== 0 : true,
            answeredThisRound: i % 2 === 0,
          }));
          const serverTime = Date.now() + SKEW;
          const { remaining = 24000, ...rest } = patch;
          window.__sockets.at(-1).onmessage({
            data: JSON.stringify({
              type: 'state',
              session: {
                status: 'running',
                stream: 2,
                total: 30,
                metadata: { title: 'Graphs · Class demonstration' },
              },
              leaderboard: people,
              roster: people,
              attendance: [],
              round: 7,
              roundTotal: 30,
              currentType: 'choice',
              currentTitle: 'Connected components',
              currentPrompt: 'How many connected components does the graph have?',
              currentOptions: ['One', 'Two', 'Three', 'Four'],
              currentAnswer: 'Three',
              deadline: remaining ? serverTime + remaining : 0,
              pauseRemaining: 0,
              limit: 30000,
              serverTime,
              answeredCount: Math.min(37, count),
              intermission: false,
              paused: false,
              qrSvg: '',
              joinUrl: 'https://example.org/join',
              ...rest,
            }),
          });
        },
        { patch, count, offlineEvery, SKEW }
      );
    const card = p.locator('.live-question');
    const timer = p.locator('#liveTimer');
    const noOverflow = async () =>
      assert.equal(
        await p.evaluate(() => document.documentElement.scrollWidth > innerWidth),
        false,
        'The page must not scroll horizontally'
      );

    // Active question: title, prompt, type, answered of participants, server-driven timer.
    await push();
    assert.ok((await card.getAttribute('class')).includes('is-active'));
    const text = await card.innerText();
    for (const part of [
      'Question 8 / 30',
      'Connected components',
      'How many connected components',
      'Multiple choice',
      '37 / 60',
      '5 offline',
    ])
      assert.ok(text.includes(part), 'Card must show: ' + part);
    assert.match(await timer.textContent(), /^00:2[34]$/);
    assert.equal(await p.locator('.live-options li').count(), 4);
    await p.waitForFunction(() => document.getElementById('liveTimer').textContent < '00:23');

    // The answer is private and needs a separate action.
    assert.equal(await p.locator('.live-answer').count(), 0);
    assert.equal(await p.locator('.answerbox').count(), 0);
    await p.getByRole('button', { name: 'Show answer', exact: true }).click();
    assert.ok((await p.locator('.live-answer').innerText()).includes('Three'));
    await push({ answeredCount: 38 });
    assert.equal(await p.locator('.live-answer').count(), 1, 'Updates keep the answer open');
    await p.getByRole('button', { name: 'Large view', exact: true }).click();
    assert.equal(await p.locator('.live-answer').count(), 0, 'Large view hides the answer');
    await p.keyboard.press('Escape');
    assert.equal(await p.locator('.live-answer').count(), 0);
    await p.getByRole('button', { name: 'Show answer', exact: true }).click();
    await push({ round: 8, currentTitle: 'Bridges', currentAnswer: 'Two' });
    assert.equal(await p.locator('.live-answer').count(), 0, 'A new question hides the answer');

    // +15 seconds moves the server deadline.
    await push({ remaining: 39000 });
    assert.match(await timer.textContent(), /^00:3[89]$/);
    await push({ remaining: 8000 });
    assert.ok((await timer.getAttribute('class')).includes('is-low'));

    // Pause freezes the server remainder; resume continues from it.
    await push({ paused: true, remaining: 0, pauseRemaining: 12000 });
    assert.ok((await card.getAttribute('class')).includes('is-paused'));
    assert.equal(await timer.textContent(), '00:12');
    await p.waitForTimeout(1200);
    assert.equal(await timer.textContent(), '00:12', 'Paused timer must not run');
    await push({ paused: true, remaining: 0, pauseRemaining: 27000 });
    assert.equal(await timer.textContent(), '00:27');
    await push({ remaining: 27000 });
    assert.ok((await card.getAttribute('class')).includes('is-active'));
    assert.match(await timer.textContent(), /^00:2[67]$/);

    // Waiting for the next question.
    await push({ intermission: true, remaining: 0 });
    assert.ok((await card.getAttribute('class')).includes('is-waiting'));
    assert.equal(await timer.textContent(), '--:--');
    assert.ok((await card.innerText()).toUpperCase().includes('WAITING FOR THE NEXT QUESTION'));

    // Lost socket: a distinct state, then the server state is restored.
    await push();
    await p.evaluate(() => window.__sockets.at(-1).onclose({ code: 1006 }));
    assert.ok((await card.getAttribute('class')).includes('is-reconnecting'));
    assert.equal(await timer.textContent(), '--:--');
    await p.waitForFunction(() => window.__sockets.length === 2);
    await push({ remaining: 15000 });
    assert.ok((await card.getAttribute('class')).includes('is-active'));
    assert.match(await timer.textContent(), /^00:1[45]$/);

    // Page reload: the first state message restores the round, the answer stays hidden.
    await p.reload();
    await p.getByRole('heading', { name: 'Welcome, Demo Teacher' }).waitFor();
    await p.evaluate(() => openRoom('demo-room'));
    await push({ remaining: 11000 });
    assert.ok((await card.innerText()).includes('Question 8 / 30'));
    assert.match(await timer.textContent(), /^00:1[01]$/);
    assert.equal(await p.locator('.live-answer').count(), 0);

    // Long prompt, 30 questions, empty and partly offline groups, narrow screen.
    const long = 'A very long condition with a_long_identifier_without_spaces '.repeat(60);
    for (const width of [1440, 390]) {
      await p.setViewportSize({ width, height: 1200 });
      await push({ round: 29, currentPrompt: long, currentTitle: 'Long title '.repeat(20) });
      assert.ok((await card.innerText()).includes('Question 30 / 30'));
      assert.ok(
        await p.locator('.live-prompt').evaluate((el) => el.scrollHeight > el.clientHeight),
        'A long prompt scrolls inside the card'
      );
      const height = (await card.boundingBox()).height;
      assert.ok(height < 520, 'Card height stays bounded, got ' + height + ' at ' + width);
      await noOverflow();
      await push({}, 0);
      assert.ok((await card.innerText()).includes('0 / 0'));
      assert.ok((await card.innerText()).includes('Nobody has joined yet'));
      await push({ answeredCount: 4 }, 12, 2);
      assert.ok((await card.innerText()).includes('4 / 12'));
      assert.ok((await card.innerText()).includes('6 offline'));
      await noOverflow();
    }
    await p.setViewportSize({ width: 1440, height: 1200 });

    // Non-choice question without options.
    await push({ currentType: 'graph', currentOptions: null });
    assert.equal(await p.locator('.live-options').count(), 0);
    assert.ok((await card.innerText()).includes('Build graph'));

    // The controls still reach the server.
    await p.getByRole('button', { name: 'Pause', exact: true }).click();
    await p.getByRole('button', { name: '+15 seconds', exact: true }).click();
    assert.deepEqual(await p.evaluate(() => window.__sockets.at(-1).sent), [
      { type: 'pause' },
      { type: 'addTime', ms: 15000 },
    ]);

    if (process.env.LIVE_SCREENSHOT_DIR) {
      fs.mkdirSync(process.env.LIVE_SCREENSHOT_DIR, { recursive: true });
      await push();
      await p.getByRole('button', { name: 'Show answer', exact: true }).click();
      await p.screenshot({ path: path.join(process.env.LIVE_SCREENSHOT_DIR, 'live-question.png') });
      await p.setViewportSize({ width: 390, height: 900 });
      await push({ paused: true, remaining: 0, pauseRemaining: 12000 });
      await p.screenshot({
        path: path.join(process.env.LIVE_SCREENSHOT_DIR, 'live-question-mobile.png'),
      });
      await p.setViewportSize({ width: 1440, height: 1200 });
    }

    // Finished session.
    await push({
      session: { status: 'finished', stream: 2, total: 30, metadata: { title: 'Graphs' } },
      remaining: 0,
    });
    assert.ok((await card.getAttribute('class')).includes('is-finished'));
    assert.equal(await p.locator('#liveTimer').count(), 0);
    assert.equal(await p.locator('.live-answer').count(), 0);

    assert.deepEqual(errors, []);
    console.log(
      'Live question card: active/paused/waiting/reconnecting/finished states, server-clock timer with skewed local time, +15 s, private answer reveal, reload, long prompt, 30 questions, empty and partly offline groups, mobile/desktop passed.'
    );
  } finally {
    await browser.close();
  }
})().catch((e) => {
  console.error(e);
  process.exit(1);
});
