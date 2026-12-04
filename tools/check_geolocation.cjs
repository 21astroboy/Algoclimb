// Deterministic UI fixture. No VPS, private bank, credentials or live class connections.
const { chromium, webkit } = require('playwright');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const root = path.resolve(__dirname, '..');
(async () => {
  const browserType = process.env.BROWSER_ENGINE === 'webkit' ? webkit : chromium;
  const browser = await browserType.launch({
    executablePath:
      process.env.BROWSER_ENGINE === 'webkit' ? undefined : process.env.CHROME_PATH || undefined,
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

    await p.evaluate(() => {
      window.geoPosts = [];
      window.geoCalls = 0;
      window.geoMode = 'success';
      window.geoCatalog = {
        sections: { graphs: 'Graphs' },
        tasks: [
          {
            id: 'geo-question',
            title: 'Demo question',
            prompt: 'Fixture',
            type: 'choice',
            level: 1,
            section: 'graphs',
            set: 'geo-set',
            setName: 'Geo demo',
          },
        ],
      };
      catalog = window.geoCatalog;
      picked = new Set(['geo-question']);
      api = async (url, data) => {
        if (url === '/catalog') return window.geoCatalog;
        if (url === '/rooms') return { id: 'geo-fixture-room' };
        if (url.endsWith('/settings')) {
          window.geoPosts.push(data);
          return { ok: true };
        }
        return [];
      };
      openRoom = async () => {};
      window.geoStub = {
        getCurrentPosition(ok, no, options) {
          window.geoCalls++;
          if (window.geoMode === 'fallback' && options.enableHighAccuracy) return no({ code: 2 });
          const code = { denied: 1, unavailable: 2, timeout: 3 }[window.geoMode];
          if (code) return no({ code, message: 'Browser location failure' });
          ok({
            coords: {
              latitude: 55,
              longitude: 37,
              accuracy: window.geoMode === 'imprecise' ? 800 : 10,
            },
            timestamp: Date.now(),
          });
        },
      };
      Object.defineProperty(navigator, 'geolocation', {
        configurable: true,
        value: window.geoStub,
      });
    });
    for (const [width, height] of [
      [1440, 900],
      [1440, 700],
      [1024, 768],
      [390, 844],
      [390, 667],
    ]) {
      await p.setViewportSize({ width, height });
      await p.evaluate(() => {
        closeModal();
        configure();
      });
      const checkbox = p.locator('#geoEnabled');
      await checkbox.scrollIntoViewIfNeeded();
      assert(
        await checkbox.evaluate((el) => {
          const r = el.getBoundingClientRect();
          const hit = document.elementFromPoint(r.x + r.width / 2, r.y + r.height / 2);
          return hit === el || hit?.closest('label') === el.closest('label');
        }),
        `checkbox overlapped at ${width}x${height}`
      );
      const r = await checkbox.boundingBox();
      // Actual mouse hit, without locator's retry/auto-scroll workaround.
      await p.mouse.click(r.x + r.width / 2, r.y + r.height / 2);
      assert(await checkbox.isChecked());
      await p.locator('#geoRadius').waitFor({ state: 'visible' });
      assert(await p.evaluate(() => document.documentElement.scrollWidth <= innerWidth));
    }
    await p.setViewportSize({ width: 1440, height: 1000 });
    for (const [mode, expected] of [
      ['denied', 'permission was denied'],
      ['unavailable', 'could not determine'],
      ['timeout', 'timed out'],
    ]) {
      await p.evaluate((mode) => {
        closeModal();
        configure();
        window.geoMode = mode;
      }, mode);
      await p.locator('#geoEnabled').check();
      await p.getByRole('button', { name: 'Check my location', exact: true }).click();
      await p.waitForFunction(
        (text) => document.getElementById('geoStatus').textContent.includes(text),
        expected
      );
      assert.equal(await p.evaluate(() => window.geoPosts.length), 0);
    }
    await p.evaluate(() => {
      closeModal();
      configure();
      window.geoMode = 'fallback';
    });
    await p.locator('#geoEnabled').check();
    const beforeFallback = await p.evaluate(() => window.geoCalls);
    await p.getByRole('button', { name: 'Check my location', exact: true }).click();
    await p.locator('#geoStatus').filter({ hasText: 'Location ready' }).waitFor();
    assert.equal(await p.evaluate(() => window.geoCalls), beforeFallback + 2);
    await p.locator('#geoEnabled').uncheck();
    await p.getByRole('button', { name: 'Open lobby', exact: true }).click();
    await p.waitForFunction(() => window.geoPosts.length === 1);
    assert.equal(await p.evaluate(() => window.geoPosts[0].geo), null);
    await p.evaluate(() => {
      configure();
      window.geoMode = 'success';
    });
    await p.locator('#geoEnabled').check();
    const calls = await p.evaluate(() => window.geoCalls);
    await p.locator('#geoRadius').fill('49');
    await p.getByRole('button', { name: 'Check my location', exact: true }).click();
    await p
      .getByText('Choose an attendance radius from 50 to 5000 meters.', { exact: true })
      .first()
      .waitFor();
    assert.equal(await p.evaluate(() => window.geoCalls), calls);
    await p.locator('#geoRadius').fill('200');
    await p.evaluate(() => {
      window.geoMode = 'imprecise';
    });
    await p.getByRole('button', { name: 'Check my location', exact: true }).click();
    await p.locator('#geoStatus').filter({ hasText: 'less precise' }).waitFor();
    await p.getByRole('button', { name: 'Open lobby', exact: true }).click();
    assert.equal(await p.evaluate(() => window.geoPosts.length), 1);
    await p.locator('#geoRadius').fill('1200');
    await p.getByRole('button', { name: 'Open lobby', exact: true }).click();
    await p.waitForFunction(() => window.geoPosts.length === 2);
    assert.deepEqual(await p.evaluate(() => window.geoPosts[1].geo), {
      latitude: 55,
      longitude: 37,
      accuracy: 800,
      radius: 1200,
    });
    await p.evaluate(() => {
      configure();
      window.geoMode = 'success';
    });
    await p.locator('#geoEnabled').check();
    await p.getByRole('button', { name: 'Check my location', exact: true }).click();
    await p.locator('#geoStatus').filter({ hasText: 'Location ready' }).waitFor();
    const checkedCalls = await p.evaluate(() => window.geoCalls);
    if (process.env.GEO_SCREENSHOT_DIR) {
      fs.mkdirSync(process.env.GEO_SCREENSHOT_DIR, { recursive: true });
      await p.screenshot({
        path: path.join(process.env.GEO_SCREENSHOT_DIR, 'attendance-setup.en.png'),
      });
    }
    await p.getByRole('button', { name: 'Open lobby', exact: true }).click();
    await p.waitForFunction(() => window.geoPosts.length === 3);
    assert.equal(await p.evaluate(() => window.geoCalls), checkedCalls);
    assert.equal(await p.evaluate(() => window.geoPosts[2].geo.accuracy), 10);
    await p.evaluate(() => {
      configure();
      Object.defineProperty(navigator, 'geolocation', { configurable: true, value: undefined });
    });
    await p.locator('#geoEnabled').check();
    await p.getByRole('button', { name: 'Check my location', exact: true }).click();
    await p.locator('#geoStatus').filter({ hasText: 'HTTPS' }).waitFor();
    await p.evaluate(() => {
      closeModal();
      Object.defineProperty(navigator, 'geolocation', {
        configurable: true,
        value: window.geoStub,
      });
      window.ACI18n.setLanguage('ru');
      render();
      configure();
    });
    await p.locator('#geoEnabled').check();
    await p.getByRole('button', { name: 'Проверить моё положение', exact: true }).click();
    await p.locator('#geoStatus').filter({ hasText: 'Положение определено' }).waitFor();
    if (process.env.GEO_SCREENSHOT_DIR)
      await p.screenshot({
        path: path.join(process.env.GEO_SCREENSHOT_DIR, 'attendance-setup.ru.png'),
      });
    // Student component alone: permission failure is explained without blocking quiz controls.
    const student = await browser.newPage();
    const studentPosts = [];
    await student.addInitScript(() => {
      Object.defineProperty(navigator, 'geolocation', {
        configurable: true,
        value: {
          getCurrentPosition(ok, no, options) {
            if (window.studentFallback) {
              if (options.enableHighAccuracy) return no({ code: 3 });
              return ok({
                coords: { latitude: 55, longitude: 37, accuracy: 80 },
                timestamp: Date.now(),
              });
            }
            no({ code: 1 });
          },
        },
      });
    });
    await student.route('https://student.test/**', (route) => {
      const url = new URL(route.request().url());
      if (url.pathname.startsWith('/api/attendance/')) {
        if (route.request().method() === 'POST') studentPosts.push(route.request().postDataJSON());
        return route.fulfill({
          json:
            route.request().method() === 'POST' ? { status: 'needs_review' } : { enabled: true },
        });
      }
      if (url.pathname === '/attendance.js')
        return route.fulfill({
          contentType: 'text/javascript',
          body: fs.readFileSync(path.join(root, 'frontend/attendance.js'), 'utf8'),
        });
      return route.fulfill({
        contentType: 'text/html',
        body: '<button id="quiz" onclick="this.textContent=\'Answer still works\'">Answer quiz</button><script src="/attendance.js"></script>',
      });
    });
    await student.goto('https://student.test/?room=geo-fixture-room');
    await student.evaluate(() =>
      window.dispatchEvent(
        new CustomEvent('algoclimb-joined', {
          detail: { nick: 'Demo Student', resume: 'local-test-only' },
        })
      )
    );
    await student.getByRole('button', { name: 'Confirm attendance', exact: true }).click();
    await student.getByText(/Location permission denied/).waitFor();
    assert.equal(studentPosts.length, 1);
    assert.equal(studentPosts[0].unavailable, true);
    assert(!('latitude' in studentPosts[0]));
    await student.getByRole('button', { name: 'Answer quiz', exact: true }).click();
    await student.getByRole('button', { name: 'Answer still works', exact: true }).waitFor();
    await student.evaluate(() => {
      window.studentFallback = true;
    });
    await student.getByRole('button', { name: 'Confirm attendance', exact: true }).click();
    await student.getByText('Attendance needs teacher review', { exact: true }).waitFor();
    assert.equal(studentPosts.length, 2);
    assert.equal(studentPosts[1].accuracy, 80);
    assert.deepEqual(errors, []);
    console.log(
      `${process.env.BROWSER_ENGINE || 'chromium'} geolocation: unobstructed native checkbox, five viewport sizes, denial/unavailable/timeout, radius/accuracy, optional save, cached reading, EN/RU and independent student fallback passed`
    );
  } finally {
    await browser.close();
  }
})().catch((e) => {
  console.error(e);
  process.exitCode = 1;
});
