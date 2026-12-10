/* Isolated real-browser check of the personal question editor; start a fresh server with the
   LOCAL-TEST-ONLY key and a temporary RUNTIME_DIR (see .github/workflows/ci.yml). */
const { chromium } = require('playwright');
const assert = require('node:assert/strict');
const base = process.env.WORKSPACE_TEST_URL || 'http://127.0.0.1:8099';
const stamp = Date.now();

(async () => {
  const browser = await chromium.launch({
    executablePath: process.env.CHROME_PATH || undefined,
    channel: process.env.SCREENSHOT_BROWSER || undefined,
  });
  try {
    const errors = [];
    // Administrator (owner of the server) invites two teachers.
    const adminCtx = await browser.newContext();
    const admin = await adminCtx.newPage();
    admin.on('pageerror', (e) => errors.push(e.message));
    await admin.goto(base + '/workspace');
    const initialized = (await (await adminCtx.request.get(base + '/api/workspace/status')).json())
      .initialized;
    if (!initialized) {
      await admin.locator('#bootstrapKey').fill('LOCAL-TEST-ONLY');
      await admin.locator('#authName').fill('Demo Owner');
      await admin.locator('#authSubject').fill('Algorithms and Graphs');
    }
    await admin.locator('#authEmail').fill('owner@example.org');
    await admin.locator('#authPassword').fill('local-test-password-123');
    await admin.locator('#authForm button').click();
    await admin.getByRole('heading', { name: 'Welcome, Demo Owner' }).waitFor();

    async function teacher(name) {
      const invite = await (
        await adminCtx.request.post(base + '/api/workspace/admin/invite', {
          data: { email: `${name}-${stamp}@example.org`, sections: ['graphs'] },
        })
      ).json();
      const ctx = await browser.newContext({ viewport: { width: 1440, height: 1000 } });
      const page = await ctx.newPage();
      page.on('pageerror', (e) => errors.push(e.message));
      await page.goto(base + '/workspace#invite=' + invite.token);
      await page.locator('#authName').fill(name);
      await page.locator('#authSubject').fill('Graphs');
      await page.locator('#authPassword').fill('editor-test-password');
      await page.locator('#authForm button').click();
      await page.getByRole('heading', { name: 'Welcome, ' + name }).waitFor();
      return { ctx, page };
    }
    const author = await teacher('Editor');
    const stranger = await teacher('Stranger');
    const p = author.page;

    await p.getByRole('button', { name: 'Question library', exact: true }).click();
    await p.getByRole('button', { name: 'New personal set', exact: true }).click();
    await p.locator('#setTitle').fill('Browser drafts');
    await p.getByRole('button', { name: 'Create set', exact: true }).click();
    await p.getByRole('dialog', { name: 'Browser drafts' }).waitFor();

    const cases = [
      {
        type: 'choice',
        title: 'Choice question',
        fields: { '#choiceOptions': 'Alpha\nBeta\nGamma', '#choiceAnswer': '2' },
        answer: 'Beta',
      },
      {
        type: 'graph',
        title: 'Graph question',
        fields: { '#graphNodes': 'A B C', '#graphEdges': 'A B\nB C' },
        answer: 'A–B',
      },
      {
        type: 'order',
        title: 'Order question',
        fields: {
          '#orderNodes': 'A B C',
          '#orderEdges': 'A B\nA C',
          '#orderStart': 'A',
        },
        answer: 'BFS from A',
      },
      {
        type: 'sort',
        title: 'Sort question',
        fields: { '#sortArray': '3 1 2', '#sortSteps': '1' },
        answer: '[1, 2, 3]',
      },
      {
        type: 'blank',
        title: 'Blank question',
        fields: { '#blankTemplate': 'x = ___', '#blankAnswers': '1 | one' },
        answer: '1 (or: one)',
      },
    ];
    async function fillCase(page, c) {
      await page.selectOption('#taskType', c.type);
      await page.locator('#taskTitle').fill(c.title);
      await page.locator('#taskPrompt').fill('Prompt for ' + c.title);
      for (const [selector, value] of Object.entries(c.fields))
        await page.locator(selector).fill(value);
    }
    for (const c of cases) {
      await p.getByRole('button', { name: 'Add question', exact: true }).click();
      await fillCase(p, c);
      await p.getByRole('button', { name: 'Check & preview', exact: true }).click();
      await p
        .locator('#taskPreview')
        .getByText('Reference answer accepted by the grader')
        .waitFor();
      const preview = await p.locator('#taskPreview').textContent();
      assert.ok(preview.includes(c.answer), `${c.type} preview shows the answer key: ${preview}`);
      await p.getByRole('button', { name: 'Save question', exact: true }).click();
      await p.getByRole('dialog', { name: 'Browser drafts' }).waitFor();
      await p.locator('.modal').getByRole('cell', { name: c.title, exact: true }).waitFor();
    }

    // The error is shown before saving; nothing is stored.
    await p.getByRole('button', { name: 'Add question', exact: true }).click();
    await fillCase(p, {
      ...cases[0],
      title: 'Broken choice',
      fields: { ...cases[0].fields, '#choiceAnswer': '9' },
    });
    await p.getByRole('button', { name: 'Check & preview', exact: true }).click();
    await p.locator('#formError').waitFor({ state: 'visible' });
    await p.getByRole('button', { name: 'Save question', exact: true }).click();
    await p.locator('#formError').waitFor({ state: 'visible' });
    assert.ok(/option/.test(await p.locator('#formError').textContent()));
    await p.getByRole('button', { name: '← Back / Close' }).click();
    await p.getByRole('button', { name: 'Edit questions', exact: true }).click();
    assert.equal(await p.locator('.modal').getByRole('cell', { name: 'Broken choice' }).count(), 0);

    // Editing creates v2; archiving hides the question from the library selection.
    const row = p.locator('.modal tr', { hasText: 'Choice question' });
    await row.getByRole('button', { name: 'Edit', exact: true }).click();
    await p.locator('#taskTitle').fill('Choice question fixed');
    await p.getByRole('button', { name: 'Save question', exact: true }).click();
    await p.locator('.modal tr', { hasText: 'Choice question fixed' }).getByText('v2').waitFor();
    const sortRow = p.locator('.modal tr', { hasText: 'Sort question' });
    await sortRow.getByRole('button', { name: 'Archive', exact: true }).click();
    await p.getByRole('button', { name: 'Archive', exact: true }).click();
    await p.locator('.modal tr', { hasText: 'Sort question' }).getByText('archived').waitFor();
    await p.getByRole('button', { name: '← Back / Close' }).click();
    const library = await p.locator('main').textContent();
    assert.ok(library.includes('Choice question fixed'));
    assert.ok(!library.includes('Sort question'));

    // A stale second editor is told to reload instead of overwriting the newer version.
    await p.getByRole('button', { name: 'Edit questions', exact: true }).click();
    await p
      .locator('tr', { hasText: 'Choice question fixed' })
      .getByRole('button', { name: 'Edit', exact: true })
      .click();
    const sets = await (await author.ctx.request.get(base + '/api/workspace/sets')).json();
    const setId = sets.find((s) => s.title === 'Browser drafts').id;
    const detail = await (
      await author.ctx.request.get(base + '/api/workspace/sets/' + setId)
    ).json();
    const choice = detail.tasks.find((t) => t.title === 'Choice question fixed');
    const other = await author.ctx.request.post(
      `${base}/api/workspace/sets/${setId}/tasks/${choice.id}`,
      {
        data: { task: { ...choice, title: 'Edited in another tab' }, base_version: choice.version },
      }
    );
    assert.equal(other.status(), 200);
    await p.locator('#taskTitle').fill('Edited in this tab');
    await p.getByRole('button', { name: 'Save question', exact: true }).click();
    await p.locator('.modal tr', { hasText: 'Edited in another tab' }).waitFor();
    assert.equal(
      await p.locator('.modal').getByRole('cell', { name: 'Edited in this tab' }).count(),
      0
    );

    // Narrow screen: the editor form stays inside the viewport.
    await p.setViewportSize({ width: 390, height: 800 });
    await p
      .locator('tr', { hasText: 'Edited in another tab' })
      .getByRole('button', { name: 'Edit', exact: true })
      .click();
    await p.locator('#taskTitle').waitFor();
    const overflow = await p.evaluate(() => {
      const modal = document.querySelector('.modal.task-editor');
      return {
        page: document.documentElement.scrollWidth - innerWidth,
        modal: modal.scrollWidth - modal.clientWidth,
      };
    });
    assert.ok(overflow.page <= 1 && overflow.modal <= 1, JSON.stringify(overflow));
    assert.ok(await p.locator('#taskTitle').isVisible());
    await p.setViewportSize({ width: 1440, height: 1000 });

    // Another teacher and the administrator cannot read or change the draft.
    for (const ctx of [stranger.ctx, adminCtx]) {
      assert.equal((await ctx.request.get(base + '/api/workspace/sets/' + setId)).status(), 404);
      const write = await ctx.request.post(
        `${base}/api/workspace/sets/${setId}/tasks/${choice.id}`,
        {
          data: { task: choice, base_version: 3 },
        }
      );
      assert.equal(write.status(), 404);
    }
    const foreign = await stranger.page.evaluate(() => document.body.textContent);
    assert.ok(!foreign.includes('Browser drafts'));
    await stranger.page.getByRole('button', { name: 'Question library', exact: true }).click();
    assert.ok(!(await stranger.page.locator('main').textContent()).includes('Browser drafts'));
    assert.deepEqual(errors, []);
    await author.ctx.close();
    await stranger.ctx.close();
    await adminCtx.close();
    console.log(
      'Personal editor: five types, preview, archive, versions, stale edit, narrow screen and isolation passed.'
    );
  } finally {
    await browser.close();
  }
})().catch((e) => {
  console.error(e);
  process.exitCode = 1;
});
