// Deterministic UI fixture for the attendance-eligible grading leaderboard.
// No VPS, private bank, credentials or live class connections; all participants are fictional.
const { chromium } = require('playwright');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const root = path.resolve(__dirname, '..');
const results = [
  ['Ada Fixture', 100],
  ['Bo Fixture', 90],
  ['Cy Fixture', 80],
  ['Di Fixture', 80], // same score as Cy: the saved place decides, never the name or status
  ['Eve Fixture', 70],
  ['Fay Fixture', 60],
  ['Gus Fixture', 50],
].map(([nick, total], i) => ({ nick, total, place: i + 1 }));
const initialChecks = () => [
  { nick: 'Ada Fixture', status: 'confirmed' },
  // Bo has no check at all.
  { nick: 'Cy Fixture', status: 'in_zone' },
  { nick: 'Di Fixture', status: 'confirmed' },
  { nick: 'Eve Fixture', status: 'needs_review' },
  { nick: 'Fay Fixture', status: 'rejected' },
  { nick: 'Gus Fixture', status: 'outside' },
];
(async () => {
  const browser = await chromium.launch({
    executablePath: process.env.CHROME_PATH || undefined,
    channel: process.env.SCREENSHOT_BROWSER || undefined,
  });
  try {
    const ctx = await browser.newContext({
      viewport: { width: 1440, height: 1100 },
      acceptDownloads: true,
    });
    const p = await ctx.newPage();
    const errors = [];
    const posted = [];
    let checks = initialChecks();
    let canReview = true;
    p.on('pageerror', (e) => errors.push(e.message));
    const reportData = () => ({
      session: { id: 7, title: 'Grading fixture', date: '2026-12-10' },
      participants: results.map((r) => ({ nick: r.nick })),
      questions: [],
      answers: [],
      results,
      checks,
      events: [],
      canReview,
    });
    await p.route('https://climb.test/**', async (route) => {
      const url = new URL(route.request().url());
      const pathname = url.pathname;
      if (pathname.startsWith('/api/workspace')) {
        if (pathname.endsWith('/sessions/7/attendance')) {
          const body = route.request().postDataJSON();
          posted.push(body);
          checks = [
            ...checks.filter((c) => c.nick !== body.nick),
            { nick: body.nick, status: body.status },
          ];
          return route.fulfill({ json: { ok: true } });
        }
        if (pathname.endsWith('/sessions/7')) return route.fulfill({ json: reportData() });
        const data = pathname.endsWith('/me')
          ? {
              id: 'demo',
              role: 'teacher',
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
            : file.endsWith('.json')
              ? 'application/json'
              : 'text/html',
        body: fs.readFileSync(path.join(root, 'frontend', file), 'utf8'),
      });
    });
    await p.addInitScript(() => {
      try {
        localStorage.setItem('ac.language', 'en');
      } catch {}
    });
    await p.goto('https://climb.test/workspace');
    await p.getByRole('heading', { name: 'Welcome, Demo Teacher' }).waitFor();
    const open = async () => {
      await p.evaluate(() => openReport(7));
      await p.locator('.tabs').getByRole('button', { name: 'Leaderboard', exact: true }).click();
    };
    const group = (name) => p.getByRole('group', { name, exact: true });
    const choose = (groupName, name) =>
      group(groupName).getByRole('button', { name, exact: true }).click();
    const pressed = (groupName) =>
      group(groupName).locator('button[aria-pressed="true"]').textContent();
    // First table on the tab, as [first cell, second cell, third cell] per row.
    const rows = (index = 0) =>
      p
        .locator('.tablewrap')
        .nth(index)
        .locator('tbody tr')
        .evaluateAll((list) =>
          list.map((row) => [...row.cells].slice(0, 4).map((c) => c.textContent.trim()))
        );
    const summary = () => p.locator('main .grading-summary').textContent();

    // Default: untouched overall ranking, conservative rule selected and visible.
    await open();
    assert.equal(await pressed('Ranking'), 'All participants');
    assert.equal(await pressed('Eligibility rule'), 'Manual confirmation only');
    assert.deepEqual(
      (await rows()).map((r) => r.slice(0, 3)),
      results.map((r) => [String(r.place), r.nick, String(r.total)])
    );
    assert.match(await summary(), /^2 \/ 7 eligible for grading · 4 awaiting review · 1 marked/);

    // Manual rule: an in-zone reading alone does not admit; original rank and score stay visible.
    await choose('Ranking', 'Eligible for grading');
    assert.deepEqual(await rows(), [
      ['1', '1', 'Ada Fixture', '100'],
      ['2', '4', 'Di Fixture', '80'],
    ]);
    assert.deepEqual(
      (await rows(1)).map((r) => r.slice(0, 2)),
      [
        ['2', 'Bo Fixture'],
        ['3', 'Cy Fixture'],
        ['5', 'Eve Fixture'],
        ['6', 'Fay Fixture'],
        ['7', 'Gus Fixture'],
      ]
    );

    // Manual-or-zone rule: Cy enters before Di, exactly as the saved tie order has them.
    await choose('Eligibility rule', 'Manual confirmation or confident in-zone');
    assert.deepEqual(await rows(), [
      ['1', '1', 'Ada Fixture', '100'],
      ['2', '3', 'Cy Fixture', '80'],
      ['3', '4', 'Di Fixture', '80'],
    ]);
    assert.match(await summary(), /^3 \/ 7 eligible for grading · 3 awaiting review · 1 marked/);

    // Export shows unreviewed participants first and uses the rule that is on screen.
    const csvOf = async (button) => {
      const pending = p.waitForEvent('download');
      await p.getByRole('dialog').getByRole('button', { name: button, exact: true }).click();
      const download = await pending;
      const text = fs.readFileSync(await download.path(), 'utf8').replace(/^﻿/, '');
      return {
        name: download.suggestedFilename(),
        lines: text.split('\r\n').map((line) => JSON.parse('[' + line + ']')),
      };
    };
    await p.getByRole('button', { name: 'Export CSV', exact: true }).click();
    const dialog = p.getByRole('dialog');
    await dialog.getByText('Manual confirmation or confident in-zone', { exact: true }).waitFor();
    assert.deepEqual(
      await dialog
        .locator('.grading-pending li')
        .evaluateAll((list) => list.map((li) => li.textContent.replace(/\s+/g, ' ').trim())),
      ['#2 Bo Fixture not checked', '#5 Eve Fixture needs review', '#7 Gus Fixture outside']
    );
    const zoneCsv = await csvOf('Eligible for grading · CSV');
    assert.ok(zoneCsv.name.endsWith('_7_grading-manual-or-zone.csv'), zoneCsv.name);
    assert.deepEqual(zoneCsv.lines, [
      ['Grading rank', 'Overall rank', 'Student', 'Score', 'Attendance', 'Eligibility rule'],
      ['1', '1', 'Ada Fixture', '100', 'confirmed', 'Manual confirmation or confident in-zone'],
      ['2', '3', 'Cy Fixture', '80', 'in_zone', 'Manual confirmation or confident in-zone'],
      ['3', '4', 'Di Fixture', '80', 'confirmed', 'Manual confirmation or confident in-zone'],
    ]);
    const allCsv = await csvOf('All participants · CSV');
    assert.ok(allCsv.name.endsWith('_7_all.csv'), allCsv.name);
    assert.deepEqual(
      allCsv.lines.slice(1).map((l) => l.slice(0, 3)),
      results.map((r) => [String(r.place), r.nick, String(r.total)])
    );
    assert.equal(allCsv.lines[2][3], 'not_checked');

    // Detailed export: the scope selector sends the on-screen rule to the server for every dataset.
    const detail = async (button) => {
      const pending = p.waitForEvent('download');
      await dialog.getByRole('button', { name: button, exact: true }).click();
      const url = new URL((await pending).url());
      assert.equal(url.pathname, '/api/workspace/sessions/7/export');
      return Object.fromEntries(url.searchParams);
    };
    await dialog.locator('#exportScope').selectOption('eligible');
    assert.deepEqual(await detail('Answers · CSV'), {
      dataset: 'answers',
      format: 'csv',
      rule: 'manual_or_zone',
    });
    assert.deepEqual(await detail('Workbook · XLSX'), {
      dataset: 'all',
      format: 'xlsx',
      rule: 'manual_or_zone',
    });
    await dialog.locator('#exportScope').selectOption('all');
    assert.deepEqual(await detail('Events · CSV'), {
      dataset: 'events',
      format: 'csv',
      rule: 'all',
    });
    await dialog.getByRole('button', { name: 'Review attendance', exact: true }).click();
    assert.equal(await p.locator('.modalback').count(), 0);
    assert.equal(await pressed('Ranking'), 'Eligible for grading');

    // A manual decision is saved and the eligible list is recalculated at once.
    await choose('Eligibility rule', 'Manual confirmation only');
    await p
      .getByRole('row', { name: /Bo Fixture/ })
      .getByRole('button', { name: 'Confirm presence', exact: true })
      .click();
    await p
      .locator('.tablewrap')
      .first()
      .getByRole('cell', { name: 'Bo Fixture', exact: true })
      .waitFor();
    assert.deepEqual(posted, [{ nick: 'Bo Fixture', status: 'confirmed' }]);
    assert.deepEqual(await rows(), [
      ['1', '1', 'Ada Fixture', '100'],
      ['2', '2', 'Bo Fixture', '90'],
      ['3', '4', 'Di Fixture', '80'],
    ]);
    await p.getByRole('button', { name: 'Export CSV', exact: true }).click();
    const manualCsv = await csvOf('Eligible for grading · CSV');
    assert.ok(manualCsv.name.endsWith('_7_grading-manual.csv'), manualCsv.name);
    assert.deepEqual(
      manualCsv.lines.slice(1).map((l) => l.slice(0, 3)),
      [
        ['1', '1', 'Ada Fixture'],
        ['2', '2', 'Bo Fixture'],
        ['3', '4', 'Di Fixture'],
      ]
    );
    await p.keyboard.press('Escape');
    if (await p.locator('.modalback').count())
      await p.getByRole('button', { name: '← Back / Close', exact: true }).click();
    // Revoking the confirmation removes the student again without touching the overall rank.
    await p
      .getByRole('row', { name: /Bo Fixture/ })
      .getByRole('button', { name: 'Not present', exact: true })
      .click();
    await p
      .locator('.tablewrap')
      .nth(1)
      .getByRole('cell', { name: 'Bo Fixture', exact: true })
      .waitFor();
    assert.deepEqual(
      (await rows()).map((r) => r[2]),
      ['Ada Fixture', 'Di Fixture']
    );
    await choose('Ranking', 'All participants');
    assert.deepEqual(
      (await rows()).map((r) => r.slice(0, 3)),
      results.map((r) => [String(r.place), r.nick, String(r.total)])
    );

    // A session without any location check or decision admits nobody under either rule.
    checks = [];
    await open();
    for (const rule of ['Manual confirmation only', 'Manual confirmation or confident in-zone']) {
      await choose('Eligibility rule', rule);
      await choose('Ranking', 'Eligible for grading');
      assert.match(await summary(), /^0 \/ 7 eligible for grading · 7 awaiting review/);
      assert.equal(
        await p.locator('.tablewrap').first().locator('tbody td.empty').count(),
        1,
        rule
      );
    }
    await p
      .getByText(
        'No confident in-zone location results in this session: only manual confirmations count.',
        { exact: true }
      )
      .waitFor();
    // `not_required` is a recorded "no location check" status, not an admission.
    checks = results.map((r) => ({ nick: r.nick, status: 'not_required' }));
    await open();
    await choose('Eligibility rule', 'Manual confirmation or confident in-zone');
    assert.match(await summary(), /^0 \/ 7 eligible for grading/);

    // A reader without review rights still sees both rankings but no decision buttons.
    checks = initialChecks();
    canReview = false;
    await open();
    await choose('Ranking', 'Eligible for grading');
    assert.equal((await rows()).length, 2);
    assert.equal(await p.getByRole('button', { name: 'Confirm presence', exact: true }).count(), 0);
    assert.equal(await p.getByRole('button', { name: 'Not present', exact: true }).count(), 0);
    canReview = true;

    // Narrow screen: controls wrap, tables scroll inside their own wrapper.
    await p.setViewportSize({ width: 390, height: 844 });
    await open();
    await choose('Ranking', 'Eligible for grading');
    await choose('Eligibility rule', 'Manual confirmation or confident in-zone');
    const layout = await p.evaluate(() => ({
      page: document.documentElement.scrollWidth - document.documentElement.clientWidth,
      controls: [...document.querySelectorAll('.segmented button')].every((b) => {
        const r = b.getBoundingClientRect();
        return r.left >= 0 && r.right <= innerWidth + 1;
      }),
    }));
    assert.ok(layout.page <= 1, 'page overflows horizontally by ' + layout.page);
    assert.ok(layout.controls, 'a ranking/rule control is cut off on a narrow screen');
    await p.getByRole('button', { name: 'Export CSV', exact: true }).click();
    assert.ok(
      await p.getByRole('dialog').evaluate((el) => el.getBoundingClientRect().right <= innerWidth)
    );
    await p.getByRole('button', { name: '← Back / Close', exact: true }).click();
    if (process.env.GRADING_SCREENSHOT_DIR)
      await p.screenshot({
        path: path.join(process.env.GRADING_SCREENSHOT_DIR, 'grading-narrow.png'),
        fullPage: true,
      });

    // Russian interface uses the same rule and numbers.
    await p.setViewportSize({ width: 1440, height: 1100 });
    await p.evaluate(() => toggleLanguage());
    await p.getByRole('group', { name: 'Правило допуска', exact: true }).waitFor();
    assert.equal(
      await p
        .getByRole('group', { name: 'Рейтинг', exact: true })
        .locator('button[aria-pressed="true"]')
        .textContent(),
      'Допущенные к оцениванию'
    );
    assert.match(await summary(), /^3 \/ 7 допущено к оцениванию · 3 ожидают проверки/);
    assert.deepEqual(
      (await rows()).map((r) => r.slice(0, 3)),
      [
        ['1', '1', 'Ada Fixture'],
        ['2', '3', 'Cy Fixture'],
        ['3', '4', 'Di Fixture'],
      ]
    );
    if (process.env.GRADING_SCREENSHOT_DIR)
      await p.screenshot({
        path: path.join(process.env.GRADING_SCREENSHOT_DIR, 'grading-desktop.ru.png'),
        fullPage: true,
      });
    assert.deepEqual(errors, []);
    console.log(
      'Grading leaderboard: view/rule switching, preserved overall rank and tie order, review recalculation, no implicit admission, export parity, narrow layout and RU passed'
    );
  } finally {
    await browser.close();
  }
})().catch((e) => {
  console.error(e);
  process.exit(1);
});
