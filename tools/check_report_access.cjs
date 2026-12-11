/* Report read grants in a real browser: recipient list, optional term, row revocation,
   three-rights explanation, narrow screen, Russian interface and role limits.
   Start an isolated server (temporary RUNTIME_DIR, LOCAL-TEST-ONLY key, public fixture bank);
   may run after check_accounts.cjs on the same server. All accounts are fictional. */
const { chromium } = require('playwright');
const assert = require('node:assert/strict');
const base = process.env.WORKSPACE_TEST_URL || 'http://127.0.0.1:8099';
const password = 'local-test-password-123';
const stamp = Date.now();
(async () => {
  const browser = await chromium.launch({
    executablePath: process.env.CHROME_PATH || undefined,
    channel: process.env.SCREENSHOT_BROWSER || undefined,
  });
  const errors = [];
  const post = async (ctx, path, data) => {
    const r = await ctx.request.post(base + '/api/workspace' + path, { data });
    assert.ok(r.ok(), path + ' → ' + r.status() + ' ' + (await r.text()));
    return r.json();
  };
  const get = (ctx, path) => ctx.request.get(base + '/api/workspace' + path);
  const page = async (ctx) => {
    const p = await ctx.newPage();
    p.on('pageerror', (e) => errors.push(e.message));
    await p.goto(base + '/workspace');
    await p.getByRole('button', { name: 'My sessions', exact: true }).waitFor();
    return p;
  };
  try {
    // Administrator: bootstrap a fresh server or sign in to the one check_accounts.cjs prepared.
    const admin = await browser.newContext({ viewport: { width: 1440, height: 1000 } });
    const { initialized } = await (await get(admin, '/status')).json();
    await post(admin, initialized ? '/login' : '/setup', {
      key: 'LOCAL-TEST-ONLY',
      email: 'owner@example.org',
      name: 'Demo Owner',
      subject: 'Algorithms and Graphs',
      password,
    });
    const teacher = async (name, viewport = { width: 1440, height: 1000 }) => {
      const email = name.toLowerCase().replace(/\W+/g, '-') + '-' + stamp + '@example.org';
      const { token } = await post(admin, '/admin/invite', { email, sections: ['algorithms'] });
      const ctx = await browser.newContext({ viewport });
      const user = await post(ctx, '/activate', { token, name, subject: 'Algorithms', password });
      return { ctx, email, id: user.id };
    };
    const owner = await teacher('Olga Owner');
    const colleague = await teacher('Colin Colleague');
    const pendingEmail = 'pending-' + stamp + '@example.org';
    await post(admin, '/admin/invite', { email: pendingEmail, sections: ['algorithms'] });

    // The report owner runs a real one-question session with one fictional student.
    const task = {
      id: 'access-stack-' + stamp,
      title: 'Stack discipline',
      prompt: 'Which rule does a stack follow?',
      type: 'choice',
      options: ['LIFO', 'FIFO'],
      answer: 0,
      section: 'algorithms',
      timeLimit: 30,
    };
    const title = 'Access class ' + stamp;
    const imported = await post(owner.ctx, '/import', {
      title,
      section: 'algorithms',
      mode: 'once',
      tasks: [task],
    });
    await post(owner.ctx, '/rooms/' + imported.room + '/settings', {
      title,
      reveal: 'after',
      importId: imported.import_id,
    });
    const p = await page(owner.ctx);
    await p.evaluate(
      ({ id, importId, title }) => {
        localStorage.setItem('ac.prep.' + id, JSON.stringify({ title, importId }));
        return openRoom(id);
      },
      { id: imported.room, importId: imported.import_id, title }
    );
    await p.getByRole('button', { name: 'Start session', exact: true }).waitFor();
    const studentCtx = await browser.newContext();
    const student = await studentCtx.newPage();
    student.on('pageerror', (e) => errors.push(e.message));
    await student.goto(base + '/?room=' + imported.room);
    await student.locator('#nick').fill('Student access');
    await student.locator('#joinBtn').click();
    await student.locator('#lobby').waitFor({ state: 'visible' });
    await p.getByText('Student access', { exact: true }).waitFor();
    await p.getByRole('button', { name: 'Start session', exact: true }).click();
    await student.getByRole('button', { name: 'LIFO', exact: true }).click();
    await student.locator('#done').waitFor({ state: 'visible' });
    await p.getByRole('button', { name: 'Open saved report' }).waitFor();
    const sessions = await (await get(owner.ctx, '/sessions')).json();
    const sid = sessions.find((s) => s.title === title).id;
    const access = '/sessions/' + sid + '/access';

    // Owner: Share report opens the list with the explanation of the three rights.
    const dialog = p.getByRole('dialog');
    const list = p.locator('#accessList tbody tr');
    const openShare = async (target = p) => {
      await target.evaluate((id) => openReport(id), sid);
      await target.getByRole('button', { name: 'Share report', exact: true }).click();
      await target.getByRole('dialog').waitFor();
    };
    await openShare();
    const rights = await dialog.locator('.access-rights').textContent();
    for (const text of ['Subject access.', 'Report reading.', 'Room control.', 'cannot share'])
      assert.ok(rights.includes(text), text);
    assert.ok((await p.locator('#accessList').textContent()).includes('No records yet.'));

    // Grant with a term to an active colleague, without a term to a pending invitation.
    const day = await p.evaluate(() => accessDay(new Date(Date.now() + 7 * 86400000)));
    await p.locator('#shareEmail').fill(colleague.email);
    await p.locator('#shareUntil').fill(day);
    await dialog.getByRole('button', { name: 'Grant view access', exact: true }).click();
    await list.filter({ hasText: colleague.email }).waitFor();
    await p.locator('#shareEmail').fill(pendingEmail);
    await dialog.getByRole('button', { name: 'Grant view access', exact: true }).click();
    await list.filter({ hasText: pendingEmail }).waitFor();
    assert.equal(await list.count(), 2);
    const colleagueRow = list.filter({ hasText: colleague.email });
    const pendingRow = list.filter({ hasText: pendingEmail });
    const cells = (row) => row.locator('td').allTextContents();
    let c = await cells(colleagueRow);
    assert.ok(c[0].includes('Colin Colleague'));
    assert.ok(c[1].includes('Olga Owner'), 'grantor is shown');
    assert.ok(/\d/.test(c[1].replace('Olga Owner', '')), 'grant time is shown');
    assert.equal(c[2], 'Activated');
    assert.notEqual(c[3], 'No end date');
    assert.equal(c[4], 'Can read');
    c = await cells(pendingRow);
    assert.ok(c[0].includes('No account yet'));
    assert.deepEqual(c.slice(2, 5), ['Not activated', 'No end date', 'Awaiting invitation activation']);
    const granted = (await (await get(owner.ctx, access)).json()).items;
    const term = granted.find((g) => g.email === colleague.email).expires_at;
    const endOfDay = await p.evaluate((d) => new Date(d + 'T23:59:59').getTime() / 1000, day);
    assert.equal(term, endOfDay, 'the term lasts until the end of the chosen local day');

    // The colleague reads the report but is offered no sharing; the API refuses it as well.
    const cp = await page(colleague.ctx);
    await cp.evaluate((id) => openReport(id), sid);
    await cp.getByRole('button', { name: 'Export CSV', exact: true }).waitFor();
    assert.equal(await cp.getByRole('button', { name: 'Share report', exact: true }).count(), 0);
    assert.equal((await get(colleague.ctx, access)).status(), 403);
    const reshare = await colleague.ctx.request.post(base + '/api/workspace' + access, {
      data: { email: pendingEmail, sections: ['algorithms'] },
    });
    assert.equal(reshare.status(), 403);

    // "Change term" prefills the row instead of asking for the email again.
    await pendingRow.getByRole('button', { name: 'Change term', exact: true }).click();
    await p.locator('#shareUntil').waitFor();
    assert.equal(await p.locator('#shareEmail').inputValue(), pendingEmail);
    await p.locator('#shareUntil').fill(day);
    await dialog.getByRole('button', { name: 'Grant view access', exact: true }).click();
    await pendingRow.filter({ hasNotText: 'No end date' }).waitFor();
    assert.equal((await cells(pendingRow))[4], 'Awaiting invitation activation');
    assert.equal(await list.count(), 2);

    // Revoking one row needs no email and leaves the other grant alone.
    await colleagueRow.getByRole('button', { name: 'Revoke', exact: true }).click();
    await p.locator('#toast').filter({ hasText: 'Report access revoked.' }).waitFor();
    await list.filter({ hasText: pendingEmail }).waitFor();
    assert.equal(await list.count(), 1);
    assert.equal((await get(colleague.ctx, '/sessions/' + sid)).status(), 404);
    assert.equal((await get(colleague.ctx, '/rooms')).status(), 200, 'other rights are kept');
    await dialog.locator('.access-history summary').click();
    const history = await dialog.locator('.access-history tbody tr').allTextContents();
    assert.equal(history.length, 4);
    assert.ok(history[0].includes('Revoked') && history[0].includes(colleague.email));
    assert.ok(history.every((row) => row.includes('Olga Owner')));

    // Narrow screen: the dialog fits, the table scrolls inside it, controls stay reachable.
    await p.setViewportSize({ width: 390, height: 800 });
    const fit = await p.evaluate(() => {
      const box = document.querySelector('.modal.report-access').getBoundingClientRect();
      const wrap = document.querySelector('#accessList .tablewrap').getBoundingClientRect();
      return {
        left: box.left,
        right: box.right,
        wrapRight: wrap.right,
        page: document.documentElement.scrollWidth,
        width: innerWidth,
      };
    });
    assert.ok(fit.left >= 0 && fit.right <= fit.width + 1, JSON.stringify(fit));
    assert.ok(fit.wrapRight <= fit.right + 1 && fit.page <= fit.width + 1, JSON.stringify(fit));
    await pendingRow.getByRole('button', { name: 'Revoke', exact: true }).scrollIntoViewIfNeeded();
    assert.ok(await pendingRow.getByRole('button', { name: 'Revoke', exact: true }).isVisible());
    await dialog.getByRole('button', { name: 'Grant view access', exact: true }).scrollIntoViewIfNeeded();
    assert.ok(await p.locator('#shareUntil').isVisible());
    if (process.env.ACCESS_SCREENSHOT_DIR)
      await p.screenshot({ path: process.env.ACCESS_SCREENSHOT_DIR + '/report-access-390.png' });
    await p.setViewportSize({ width: 1440, height: 1000 });
    if (process.env.ACCESS_SCREENSHOT_DIR)
      await p.screenshot({ path: process.env.ACCESS_SCREENSHOT_DIR + '/report-access-1440.png' });

    // Russian interface: static text is translated, addresses and names are not.
    await p.evaluate(() => localStorage.setItem('ac.language', 'ru'));
    await p.reload();
    await p.getByRole('button', { name: 'Мои занятия', exact: true }).waitFor();
    await p.evaluate((id) => openReport(id), sid);
    await p.getByRole('button', { name: 'Поделиться отчётом', exact: true }).click();
    await dialog.waitFor();
    const ru = await dialog.textContent();
    for (const text of [
      'Три разных права',
      'Доступ к предмету.',
      'Чтение отчёта.',
      'Управление комнатой.',
      'Ждёт активации приглашения',
      'Не активировано',
      'История выдач',
      pendingEmail,
      'Olga Owner',
    ])
      assert.ok(ru.includes(text), text);
    for (const text of ['Three separate rights', 'Awaiting invitation', 'Valid until', 'Grant history'])
      assert.ok(!ru.includes(text), text);
    await p.evaluate(() => localStorage.setItem('ac.language', 'en'));

    // Administrator: the overview lists the grant and revokes the row directly.
    const ap = await page(admin);
    await ap.getByRole('button', { name: 'Administration', exact: true }).click();
    const adminRow = ap.locator('#adminGrants tbody tr').filter({ hasText: pendingEmail });
    await adminRow.waitFor();
    const adminCells = await adminRow.locator('td').allTextContents();
    assert.ok(adminCells[0].includes(title) && adminCells[2].includes('Olga Owner'));
    assert.equal(adminCells[4], 'Awaiting invitation activation');
    await adminRow.getByRole('button', { name: 'Revoke', exact: true }).click();
    await ap.locator('#toast').filter({ hasText: 'Report access revoked.' }).waitFor();
    assert.equal(await ap.locator('#adminGrants tbody tr').filter({ hasText: pendingEmail }).count(), 0);
    assert.deepEqual((await (await get(owner.ctx, access)).json()).items, []);
    // The administrator can also manage this report from Analytics.
    await openShare(ap);
    assert.ok((await ap.locator('#accessList').textContent()).includes('No records yet.'));
    const audit = (await (await get(admin, '/admin')).json()).audit.filter((a) =>
      a.target.startsWith(sid + ':')
    );
    assert.equal(audit.filter((a) => a.action === 'session_read_access_granted').length, 3);
    assert.equal(audit.filter((a) => a.action === 'session_read_access_revoked').length, 2);

    assert.deepEqual(errors, []);
    console.log(
      'Report access: recipient list, optional term, row revocation, rights explanation, narrow screen, Russian text and role limits passed.'
    );
  } finally {
    await browser.close();
  }
})().catch((e) => {
  console.error(e);
  process.exitCode = 1;
});
