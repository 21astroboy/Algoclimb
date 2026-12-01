// Local static server and mocked workspace API: no production connections or database writes.
const { chromium } = require('playwright');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const http = require('node:http');
const root = path.resolve(__dirname, '..');
(async () => {
  const allowed = new Set([
    'workspace.html',
    'workspace.js',
    'workspace.css',
    'interactions.css',
    'site-footer.js',
    'i18n.js',
    'locales/ru.json',
    'examples/db-basics.ru.json',
  ]);
  const server = http.createServer((req, res) => {
    const pathname = new URL(req.url, 'http://127.0.0.1').pathname;
    const file = pathname === '/workspace' ? 'workspace.html' : pathname.slice(1);
    if (!allowed.has(file)) {
      res.writeHead(404);
      res.end();
      return;
    }
    res.writeHead(200, {
      'Content-Type': file.endsWith('.json')
        ? 'application/json; charset=utf-8'
        : file.endsWith('.js')
          ? 'text/javascript'
          : file.endsWith('.css')
            ? 'text/css'
            : 'text/html',
    });
    res.end(fs.readFileSync(path.join(root, 'frontend', file)));
  });
  await new Promise((resolve) => server.listen(0, '127.0.0.1', resolve));
  const base = 'http://127.0.0.1:' + server.address().port;
  const browser = await chromium.launch({
    executablePath: process.env.CHROME_PATH || undefined,
    channel: process.env.SCREENSHOT_BROWSER || undefined,
  });
  try {
    const p = await browser.newPage({
      viewport: { width: 1440, height: 1200 },
      acceptDownloads: true,
    });
    const errors = [],
      imports = [];
    p.on('pageerror', (e) => errors.push(e.message));
    p.on('request', (req) => {
      if (req.url().endsWith('/api/workspace/import')) imports.push(req.postDataJSON());
    });
    await p.route(base + '/api/workspace/**', (route) => {
      const pathname = new URL(route.request().url()).pathname;
      const data = pathname.endsWith('/import')
        ? { room: 'fixture-import', import_id: 'fixture-only', count: 20 }
        : pathname.endsWith('/me')
          ? {
              id: 'demo',
              role: 'admin',
              name: 'Demo Teacher',
              email: 'demo@example.org',
              sections: ['db'],
              subject: 'DB',
            }
          : pathname.endsWith('/catalog')
            ? { sections: { db: 'DB' }, tasks: [] }
            : [];
      return route.fulfill({ json: data });
    });
    await p.goto(base + '/workspace');
    await p.getByRole('heading', { name: 'Welcome, Demo Teacher' }).waitFor();
    await p.getByRole('button', { name: 'Upload JSON', exact: true }).click();
    await p.getByRole('heading', { name: 'Import questions', exact: true }).waitFor();
    await p.getByText('Show JSON structure', { exact: true }).click();
    await p.waitForFunction(() =>
      document.getElementById('bankExamplePreview').textContent.trim().startsWith('[')
    );
    const preview = JSON.parse(await p.locator('#bankExamplePreview').textContent());
    assert.equal(preview.length, 1);
    assert.equal(preview[0].section, 'db');
    assert.equal(typeof preview[0].answer, 'number');
    const downloadPromise = p.waitForEvent('download');
    await p.locator('#bankExampleDownload').click();
    const download = await downloadPromise;
    assert.equal(download.suggestedFilename(), 'algoclimb-db-example.ru.json');
    const downloaded = JSON.parse(fs.readFileSync(await download.path(), 'utf8'));
    assert.equal(downloaded.length, 20);
    assert.equal(downloaded.filter((t) => t.type === 'blank').length, 4);
    assert.equal(imports.length, 0);
    await p.keyboard.press('Escape');
    await p.getByRole('button', { name: 'Русский', exact: true }).click();
    await p.getByRole('button', { name: 'Загрузить JSON', exact: true }).click();
    await p.getByRole('heading', { name: 'Импорт вопросов', exact: true }).waitFor();
    await p.getByText('Показать структуру JSON', { exact: true }).click();
    await p.waitForFunction(() =>
      document.getElementById('bankExamplePreview').textContent.trim().startsWith('[')
    );
    assert.equal(
      JSON.parse(await p.locator('#bankExamplePreview').textContent())[0].id,
      preview[0].id
    );
    await p.locator('#bankTitle').fill('Базы данных: основы');
    await p.locator('#bankSubject').selectOption('db');
    await p
      .locator('#bankFile')
      .setInputFiles(path.join(root, 'frontend/examples/db-basics.ru.json'));
    await p.getByRole('button', { name: 'Проверить и импортировать', exact: true }).click();
    await p.getByRole('heading', { name: 'Подготовить занятие', exact: true }).waitFor();
    assert.equal(imports.length, 1);
    assert.equal(imports[0].tasks.length, 20);
    assert.equal(imports[0].section, 'db');
    assert.equal(imports[0].mode, 'once');
    assert.deepEqual(errors, []);
    console.log(
      'Import examples: visible EN/RU JSON preview, 20-question download, no automatic writes and sample import payload passed'
    );
  } finally {
    await browser.close();
    await new Promise((resolve) => server.close(resolve));
  }
})().catch((e) => {
  console.error(e);
  process.exitCode = 1;
});
