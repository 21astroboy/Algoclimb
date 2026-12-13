/* Isolated real-browser regression for Repeat; start a fresh server with LOCAL-TEST-ONLY key. */
const { chromium } = require('playwright');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const base = process.env.WORKSPACE_TEST_URL || 'http://127.0.0.1:8099';
const shots = process.env.REPEAT_SCREENSHOT_DIR;
(async () => {
  const browser = await chromium.launch({
    executablePath: process.env.CHROME_PATH || undefined,
    channel: process.env.SCREENSHOT_BROWSER || undefined,
  });
  try {
    const ctx = await browser.newContext({ viewport: { width: 1440, height: 1000 } });
    const p = await ctx.newPage();
    const errors = [];
    p.on('pageerror', (e) => errors.push(e.message));
    const json = async (response) => {
      assert.ok(response.ok(), response.url() + ' -> ' + response.status());
      return response.json();
    };
    const shot = async (page, name) => {
      if (!shots) return;
      fs.mkdirSync(shots, { recursive: true });
      await page.screenshot({ path: path.join(shots, name) });
    };
    await p.goto(base + '/workspace');
    const initialized = (await json(await ctx.request.get(base + '/api/workspace/status')))
      .initialized;
    if (!initialized) {
      await p.locator('#bootstrapKey').fill('LOCAL-TEST-ONLY');
      await p.locator('#authName').fill('Demo Owner');
      await p.locator('#authSubject').fill('Algorithms and Graphs');
    }
    await p.locator('#authEmail').fill('owner@example.org');
    await p.locator('#authPassword').fill('local-test-password-123');
    await p.locator('#authForm button').click();
    await p.getByRole('heading', { name: 'Welcome, Demo Owner' }).waitFor();

    // A one-session bank is run once; nothing of it is in any library afterwards.
    const title = 'Repeat workshop ' + Date.now();
    const task = {
      id: 'queue',
      title: 'Queue discipline',
      prompt: 'Which rule does a queue follow?',
      type: 'choice',
      options: ['LIFO', 'FIFO'],
      answer: 1,
    };
    const imported = await json(
      await ctx.request.post(base + '/api/workspace/import', {
        data: { title, section: 'algorithms', mode: 'once', tasks: [task] },
      })
    );
    await json(
      await ctx.request.post(base + '/api/workspace/rooms/' + imported.room + '/settings', {
        data: { title, reveal: 'after', importId: imported.import_id },
      })
    );
    await p.evaluate((id) => openRoom(id), imported.room);
    await p.getByRole('button', { name: 'Start session', exact: true }).click();
    await p.getByRole('button', { name: 'Finish session', exact: true }).waitFor();
    await p.evaluate(() => send({ type: 'finish' }));
    await p.getByRole('button', { name: 'Open saved report' }).waitFor();
    const sessions = await json(await ctx.request.get(base + '/api/workspace/sessions'));
    const source = sessions.find((s) => s.title === title);
    assert.ok(source, 'The finished session must be saved');
    const reportUrl = base + '/api/workspace/sessions/' + source.id;
    const reportBefore = await json(await ctx.request.get(reportUrl));
    const catalogBefore = await json(await ctx.request.get(base + '/api/workspace/catalog'));

    // My sessions -> Repeat: composition, source and version come first.
    await p.evaluate(() => navigate('sessions'));
    const row = p.locator('tr', { hasText: title });
    await row.getByRole('button', { name: 'Repeat', exact: true }).click();
    const dialog = p.getByRole('dialog', { name: 'Repeat session' });
    await dialog.waitFor();
    const summary = await dialog.locator('#repeatSummary').textContent();
    assert.ok(summary.includes(title));
    assert.ok(summary.includes('One-session JSON bank'));
    assert.ok(summary.includes('1 questions recorded in the session snapshot'));
    const rows = dialog.locator('#repeatQuestions tbody tr');
    assert.equal(await rows.count(), 1);
    const cells = await rows.first().textContent();
    assert.ok(cells.includes('Queue discipline'));
    assert.ok(cells.includes('One-session bank only'));
    assert.match(await rows.first().locator('code').first().textContent(), /^[0-9a-f]{8}$/);
    // The current-library alternative is named separately and explains why it is empty.
    assert.ok(
      (await dialog.locator('#repeatCurrentReason').textContent()).includes(
        'None of these questions is in your library now'
      )
    );
    assert.ok(
      (await dialog.locator('#repeatExact').textContent()).includes('not added to any library')
    );
    await shot(p, 'repeat-desktop.png');
    await dialog.getByRole('button', { name: 'Repeat exactly · 1 questions', exact: true }).click();

    // Preparation is for a new room built from the snapshot.
    const setup = p.getByRole('dialog', { name: 'Prepare session' });
    await setup.waitFor();
    assert.ok(
      (await setup.locator('#sessionSummary').textContent()).includes(
        'Exact repeat of session #' + source.id
      )
    );
    assert.equal(await setup.locator('#sessionTitle').inputValue(), title);
    await setup.locator('#sessionTitle').fill(title + ' · group 2');
    await setup.getByRole('button', { name: 'Open lobby', exact: true }).click();
    await p.getByRole('button', { name: 'Start session', exact: true }).waitFor();
    assert.ok(
      (await p.locator('.repeat-lobby').textContent()).includes(
        'Exact repeat of session #' + source.id
      )
    );
    const newRoom = await p.evaluate(() => room);
    assert.notEqual(newRoom, imported.room);
    await p.getByRole('button', { name: 'Start session', exact: true }).click();
    await p.getByRole('button', { name: 'Finish session', exact: true }).waitFor();
    await p.evaluate(() => send({ type: 'finish' }));
    await p.getByRole('button', { name: 'Open saved report' }).waitFor();

    const after = await json(await ctx.request.get(base + '/api/workspace/sessions'));
    const repeated = after.find((s) => s.title === title + ' · group 2');
    assert.ok(repeated, 'The repeat must be saved as its own session');
    assert.notEqual(repeated.id, source.id);
    assert.equal(repeated.repeat_of, source.id);
    assert.equal(repeated.source, 'snapshot');
    // The source report is unchanged, and the bank was not published anywhere.
    assert.deepEqual(await json(await ctx.request.get(reportUrl)), reportBefore);
    assert.deepEqual(
      await json(await ctx.request.get(base + '/api/workspace/catalog')),
      catalogBefore
    );
    const repeatedReport = await json(
      await ctx.request.get(base + '/api/workspace/sessions/' + repeated.id)
    );
    assert.deepEqual(repeatedReport.questions, reportBefore.questions);
    await p.evaluate(() => navigate('sessions'));
    assert.ok(
      (await p.locator('tr', { hasText: title + ' · group 2' }).textContent()).includes(
        'Exact repeat of session #' + source.id
      )
    );

    // Another teacher with a read-only grant: the report opens, the bank does not launch.
    const address = 'reader-' + Date.now() + '@example.org';
    const invite = await json(
      await ctx.request.post(base + '/api/workspace/admin/invite', {
        data: { email: address, sections: ['algorithms'] },
      })
    );
    await json(
      await ctx.request.post(base + '/api/workspace/admin/sessions/' + source.id + '/access', {
        data: { email: address, sections: ['algorithms'] },
      })
    );
    const tc = await browser.newContext({ viewport: { width: 390, height: 800 } });
    const t = await tc.newPage();
    t.on('pageerror', (e) => errors.push(e.message));
    await t.goto(base + '/workspace#invite=' + invite.token);
    await t.locator('#authName').fill('Guest Reader');
    await t.locator('#authSubject').fill('Algorithms');
    await t.locator('#authPassword').fill('guest-test-password');
    await t.locator('#authForm button').click();
    await t.getByRole('heading', { name: 'Welcome, Guest Reader' }).waitFor();
    await t.evaluate(() => navigate('sessions'));
    await t
      .locator('tr', { hasText: title })
      .first()
      .getByRole('button', { name: 'Repeat', exact: true })
      .click();
    const guest = t.getByRole('dialog', { name: 'Repeat session' });
    await guest.waitFor();
    assert.ok(
      (await guest.locator('#repeatExactReason').textContent()).includes(
        'Only the teacher who ran this session can relaunch its saved questions.'
      )
    );
    assert.ok((await guest.locator('#repeatExactNext').textContent()).length > 20);
    assert.equal(await guest.getByRole('button', { name: /Repeat exactly/ }).count(), 0);
    assert.equal(await guest.getByRole('button', { name: /Use current library/ }).count(), 0);
    const denied = await tc.request.post(reportUrl + '/repeat', { data: {} });
    assert.equal(denied.status(), 403);
    assert.deepEqual(await json(await tc.request.get(base + '/api/workspace/rooms')), []);
    // Narrow screen: the page does not scroll sideways; the table scrolls inside its wrapper.
    const fits = () =>
      t.evaluate(() => {
        const modal = document.querySelector('.modal.repeat-plan').getBoundingClientRect();
        return (
          document.documentElement.scrollWidth <= window.innerWidth &&
          modal.left >= 0 &&
          modal.right <= window.innerWidth
        );
      });
    assert.ok(await fits(), 'Repeat dialog must fit a 390 px screen');
    await shot(t, 'repeat-narrow-reader.png');
    await t.evaluate(() => closeModal());

    // Legacy session without a snapshot (fixture plan): reason, next step and the alternative.
    const libraryId = catalogBefore.tasks[0].id;
    await t.route('**/api/workspace/sessions/*/repeat', (route) =>
      route.fulfill({
        json: {
          session: { id: source.id, title: 'Legacy class' },
          source: 'legacy',
          repeatOf: null,
          recorded: false,
          checkerRecorded: false,
          questions: [
            {
              id: libraryId,
              title: catalogBefore.tasks[0].title,
              type: catalogBefore.tasks[0].type,
              section: 'algorithms',
              set: 'General questions',
              version: null,
              currentVersion: 'abcdef12',
              library: 'available',
              problem: null,
            },
            {
              id: 'deleted_long_ago',
              title: null,
              type: null,
              section: null,
              set: null,
              version: null,
              currentVersion: null,
              library: 'missing',
              problem: null,
            },
          ],
          exact: {
            available: false,
            count: 0,
            reason: 'no_snapshot',
            message:
              'This session was saved before question snapshots were recorded, so its exact questions and answer keys are not available.',
            next: 'Start the current library versions of the questions that are still available, or choose a set in the library.',
          },
          current: { available: true, taskIds: [libraryId], count: 1, missing: 1, changed: 0 },
        },
      })
    );
    const openLegacy = async () => {
      await t.locator('tr', { hasText: title }).first().getByRole('button').nth(1).click();
      await t.locator('.modal.repeat-plan').waitFor();
    };
    await openLegacy();
    const legacy = t.locator('.modal.repeat-plan');
    assert.equal(await legacy.locator('#repeatQuestions tbody tr').count(), 2);
    const legacyText = await legacy.textContent();
    assert.ok(legacyText.includes('Not recorded (legacy session)'));
    assert.ok(legacyText.includes('deleted_long_ago'));
    assert.ok(legacyText.includes('Not in your library'));
    assert.ok(legacyText.includes('saved before question snapshots were recorded'));
    assert.ok(legacyText.includes('1 of 2 questions are in your library now.'));
    assert.ok(legacyText.includes('1 questions are not in your library and will be left out.'));
    assert.equal(await legacy.getByRole('button', { name: /Repeat exactly/ }).count(), 0);
    assert.ok(await fits());
    await shot(t, 'repeat-narrow-legacy.png');
    // Russian interface: the same dialog is translated, user content is not.
    await t.evaluate(() => {
      closeModal();
      return toggleLanguage();
    });
    await openLegacy();
    const russian = await t.locator('.modal.repeat-plan').textContent();
    assert.ok(russian.includes('Точный повтор сохранённого снимка'));
    assert.ok(russian.includes('Текущая версия из библиотеки'));
    assert.ok(russian.includes('сохранено до появления снимков вопросов'));
    assert.ok(russian.includes('Legacy class'));
    assert.ok(await fits());
    await t.evaluate(() => {
      closeModal();
      return toggleLanguage();
    });
    // The alternative goes through the ordinary, permission-checked preparation.
    await openLegacy();
    await t
      .locator('.modal.repeat-plan')
      .getByRole('button', { name: 'Use current library versions · 1 questions', exact: true })
      .click();
    await t.locator('.modal.session-setup').waitFor();
    assert.ok(
      (await t.locator('#sessionSummary').textContent()).includes(
        '1 questions will be shown to students'
      )
    );
    assert.deepEqual(errors, []);
    await ctx.close();
    await tc.close();
    console.log(
      'Repeat plan (composition, source, versions), exact repeat of a one-session bank in a new room, unchanged source report, read-only refusal, legacy explanation, narrow screen and Russian passed.'
    );
  } finally {
    await browser.close();
  }
})().catch((e) => {
  console.error(e);
  process.exitCode = 1;
});
