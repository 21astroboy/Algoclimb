// Deterministic UI fixture. No VPS, private bank, credentials or live class connections.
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
    await p.route('https://climb.test/**', async (route) => {
      const url = new URL(route.request().url());
      const pathname = url.pathname;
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
    await p.goto('https://climb.test/workspace');
    await p.getByRole('heading', { name: 'Welcome, Demo Teacher' }).waitFor();

    const fixtureCatalog = {
      sections: { graphs: 'Graphs', oop: 'OOP' },
      tasks: [
        ['fixture-question', 'graphs', 'graphs1', 'Graph basics'],
        ['fixture-second', 'graphs', 'graphs1', 'Graph basics'],
        ['fixture-oop', 'oop', 'oop1', 'Classes'],
      ].map(([id, section, set, setName]) => ({
        id,
        title: id,
        prompt: 'Fixture',
        type: 'choice',
        level: 1,
        section,
        set,
        setName,
      })),
    };
    await p.evaluate((fixtureCatalog) => {
      catalog = fixtureCatalog;
      window.serverCatalog = fixtureCatalog;
      room = 'fixture';
      state = {
        session: {
          status: 'lobby',
          reveal: 'teacher',
          preparation: {
            title: 'Prepared fixture',
            stream: 7,
            taskIds: ['fixture-question'],
            timeLimits: { choice: 45 },
          },
        },
      };
      api = async (url, data) => {
        if (url === '/catalog') return window.serverCatalog;
        if (url === '/rooms') return { id: 'fixture' };
        window.savedTiming = data;
        return {};
      };
      openRoom = async () => {};
      configure();
    }, fixtureCatalog);
    const summary = p.locator('#sessionSummary');
    assert.match(await summary.textContent(), /1 questions will be shown to students/);
    assert.match(await summary.textContent(), /Graphs: Graph basics \(1\)/);
    await p.locator('summary').click();
    assert.equal(await p.locator('#sessionTitle').inputValue(), 'Prepared fixture');
    assert.equal(await p.locator('#classGroup').inputValue(), '7');
    assert.equal(await p.locator('#revealMode').inputValue(), 'teacher');
    assert.equal(await p.locator('#time-choice').inputValue(), '45');
    assert.equal(await p.locator('#time-sort').getAttribute('required'), null);
    await p.locator('#time-graph').fill('4');
    await p.getByRole('button', { name: 'Open lobby', exact: true }).click();
    await p.locator('#formError:not([hidden])').waitFor();
    assert.equal(await p.evaluate(() => window.savedTiming), undefined);
    await p.locator('#time-graph').fill('120');
    await p.getByRole('button', { name: 'Open lobby', exact: true }).click();
    await p.waitForFunction(() => window.savedTiming);
    assert.deepEqual(await p.evaluate(() => window.savedTiming.timeLimits), {
      choice: 45,
      graph: 120,
    });
    assert.deepEqual(await p.evaluate(() => window.savedTiming.taskIds), ['fixture-question']);
    await p.setViewportSize({ width: 390, height: 844 });
    await p.evaluate(() => configure());
    await p.locator('summary').click();
    assert(await p.evaluate(() => document.documentElement.scrollWidth <= innerWidth));
    await p.locator('#time-choice').fill('');
    await p.getByRole('button', { name: 'Open lobby', exact: true }).click();
    await p.waitForFunction(() => Object.keys(window.savedTiming.timeLimits).length === 0);

    // Empty selection: Open lobby must not silently agree to the whole bank.
    await p.evaluate(() => {
      window.savedTiming = undefined;
      room = null;
      state = null;
      picked = new Set();
      configure();
    });
    assert.match(await summary.textContent(), /No questions selected/);
    assert.equal(await p.locator('#useAllBank').isChecked(), false);
    await p.getByRole('button', { name: 'Open lobby', exact: true }).click();
    assert.equal(
      await p.locator('#formError:not([hidden])').textContent(),
      'Choose a question set or explicitly confirm using the whole permitted bank.'
    );
    assert.equal(await p.evaluate(() => window.savedTiming), undefined);
    assert.match(await summary.textContent(), /Use all 3 permitted questions/);
    assert.match(await summary.textContent(), /OOP: Classes \(1\)/);
    assert(await p.evaluate(() => document.documentElement.scrollWidth <= innerWidth));
    await p.locator('#useAllBank').check();
    await p.getByRole('button', { name: 'Open lobby', exact: true }).click();
    await p.waitForFunction(() => window.savedTiming);
    assert.equal(await p.evaluate(() => window.savedTiming.allBank), true);
    assert.deepEqual(await p.evaluate(() => window.savedTiming.taskIds), []);

    // Mixed subjects: the summary lists every subject and set that will be sent.
    await p.evaluate(() => {
      window.savedTiming = undefined;
      picked = new Set(['fixture-question', 'fixture-second', 'fixture-oop']);
      configure();
    });
    assert.match(await summary.textContent(), /3 questions will be shown to students/);
    assert.match(await summary.textContent(), /Graphs: Graph basics \(2\)/);
    assert.match(await summary.textContent(), /OOP: Classes \(1\)/);

    // Access is lost while the dialog is open: nothing is sent, and the loss is explained.
    await p.evaluate(() => {
      window.serverCatalog = {
        sections: { graphs: 'Graphs' },
        tasks: window.serverCatalog.tasks.filter((t) => t.section === 'graphs'),
      };
    });
    await p.getByRole('button', { name: 'Open lobby', exact: true }).click();
    await p.locator('#formError:not([hidden])').waitFor();
    assert.equal(await p.evaluate(() => window.savedTiming), undefined);
    assert.match(await summary.textContent(), /1 selected questions are no longer available/);
    assert.equal(await p.evaluate(() => picked.size), 3);
    await p.getByRole('button', { name: 'Open lobby', exact: true }).click();
    assert.equal(
      await p.locator('#formError:not([hidden])').textContent(),
      'Remove the unavailable questions before opening the lobby.'
    );
    await p.getByRole('button', { name: 'Remove unavailable questions', exact: true }).click();
    await p.getByText('2 questions will be shown to students', { exact: true }).waitFor();
    await p.getByRole('button', { name: 'Open lobby', exact: true }).click();
    await p.waitForFunction(() => window.savedTiming);
    assert.deepEqual(await p.evaluate(() => window.savedTiming.taskIds), [
      'fixture-question',
      'fixture-second',
    ]);
    assert.equal(await p.evaluate(() => window.savedTiming.allBank), false);
    assert.deepEqual(errors, []);
    console.log(
      'Session setup UI: timing fields, exact composition, empty-selection guard, explicit whole bank, mixed subjects and lost access passed'
    );
  } finally {
    await browser.close();
  }
})().catch((e) => {
  console.error(e);
  process.exitCode = 1;
});
