'use strict';
const tx = window.ACI18n?.t || ((v) => v);
const uh = window.ACI18n?.staticHTML || ((v) => v);
const ui =
  window.ACI18n?.html ||
  ((parts, ...values) => parts.reduce((out, p, i) => out + p + (values[i] ?? ''), ''));
const $ = (id) => document.getElementById(id);
const esc = (v) =>
  String(v ?? '')
    .replaceAll('&', '&amp;')
    .replaceAll('<', '&lt;')
    .replaceAll('>', '&gt;')
    .replaceAll('"', '&quot;')
    .replaceAll("'", '&#39;');
let me,
  page = 'home',
  catalog = { sections: {}, tasks: [] },
  history = [],
  rooms = [],
  requests = [],
  keys = [],
  mySets = [],
  adminData;
let room,
  socket,
  state,
  report,
  reportTab = 'overview',
  gradingView = 'all',
  gradingRule = 'manual',
  selectedStudent,
  selectedQuestion,
  answerFilter = 'all',
  questionFilter = '',
  studentFilter = '',
  section = '',
  setFilter = '',
  picked = new Set(),
  geo = null,
  pendingImport = null,
  pendingRepeat = null,
  reconnectTimer,
  retry = 0;
let operation = 0;
let libraryType = '',
  libraryLevel = '',
  librarySource = '',
  advancedOpen = false,
  randomSampleSize = 10;
const navigationTrail = [];
function rememberPage() {
  const last = navigationTrail.at(-1);
  if (!last || last.page !== page || last.room !== room) navigationTrail.push({ page, room });
  if (navigationTrail.length > 40) navigationTrail.shift();
}
async function goBack() {
  if ($('overlay').children.length) return closeModal();
  if (page === 'analytics' && report) {
    if (reportTab === 'student') return setReportTab('students');
    if (reportTab === 'question') return setReportTab('questions');
    if (reportTab !== 'overview') return setReportTab('overview');
    report = null;
    return navigate('analytics', false);
  }
  const target = navigationTrail.pop();
  if (target?.page === 'lobby' && target.room) {
    if (target.room === room || rooms.some((r) => r.id === target.room))
      return openRoom(target.room, false);
    return navigate('sessions', false);
  }
  return navigate(target?.page || 'home', false);
}
const events = new Map();
let eventId = 0;
function button(label, callback, primary = false) {
  const id = ++eventId;
  events.set(id, callback);
  return ui`<button data-action="${id}" class="${primary ? 'primary' : ''}">${esc(label)}</button>`;
}
document.addEventListener('click', (e) => {
  if (e.target.closest('[data-home]')) {
    e.preventDefault();
    closeModal();
    navigate('home').catch(fail);
    return;
  }
  const b = e.target.closest('[data-action]');
  if (b)
    Promise.resolve()
      .then(async () => {
        if (b.dataset.busy) return;
        b.dataset.busy = 'true';
        b.setAttribute('aria-busy', 'true');
        try {
          await events.get(Number(b.dataset.action))?.();
        } finally {
          delete b.dataset.busy;
          b.removeAttribute('aria-busy');
        }
      })
      .catch(fail);
});
function fail(e) {
  toast(tx(e.message || String(e)));
}
function toast(message) {
  $('toast').hidden = false;
  $('toast').className = 'toast';
  $('toast').textContent = message;
  setTimeout(() => ($('toast').hidden = true), 6500);
}
async function api(path, body, method) {
  const r = await fetch('/api/workspace' + path, {
    method: method || (body === undefined ? 'GET' : 'POST'),
    headers: body === undefined ? {} : { 'Content-Type': 'application/json' },
    body: body === undefined ? undefined : JSON.stringify(body),
  });
  let data;
  try {
    data = await r.json();
  } catch {
    throw new Error(tx('Server unavailable. Retry in a moment.'));
  }
  if (!r.ok)
    throw new Error(
      typeof data.detail === 'string' ? tx(data.detail) : tx('Please check the form fields.')
    );
  return data;
}
function heading(title, sub = '', actions = '') {
  return ui`<div class="heading"><div><h1>${esc(title)}</h1><span class="muted">${esc(sub)}</span></div><div class="row">${actions}</div></div>`;
}
let dialogTrigger;
function modal(title, html, className = '') {
  dialogTrigger = document.activeElement;
  $('app').inert = true;
  $('overlay').innerHTML =
    ui`<div class="modalback"><section role="dialog" aria-modal="true" aria-label="${esc(title)}" class="modal ${className}">${button(tx('← Back / Close'), closeModal)}<div class="space"></div><h2>${esc(title)}</h2>${html}</section></div>`;
  const dialog = $('overlay').querySelector('.session-setup');
  if (dialog) {
    // Keep controls in a separate row: a sticky footer used to cover the last checkbox in Safari.
    const actions = dialog.querySelector('.setup-actions');
    const scroll = document.createElement('div');
    scroll.className = 'setup-scroll';
    for (const child of [...dialog.childNodes]) if (child !== actions) scroll.append(child);
    dialog.insertBefore(scroll, actions);
  }
  $('overlay').querySelector('button')?.focus({ preventScroll: true });
}
function closeModal() {
  $('overlay').innerHTML = '';
  $('app').inert = false;
  if (dialogTrigger?.isConnected) dialogTrigger.focus({ preventScroll: true });
  pruneActions();
}
function input(id, label, value = '', type = 'text') {
  return ui`<label for="${id}">${esc(label)}</label><input id="${id}" class="full" type="${type}" value="${esc(value)}" required>`;
}
function field(id, label, options, value) {
  return ui`<label for="${id}">${esc(label)}</label><select id="${id}" class="full">${options.map(([v, n]) => ui`<option value="${esc(v)}" ${value === v ? 'selected' : ''}>${esc(n)}</option>`).join('')}</select>`;
}
function formError() {
  return uh('<p id="formError" class="error" hidden></p>');
}
async function formTask(fn) {
  try {
    await fn();
  } catch (e) {
    const el = $('formError');
    if (el) {
      el.hidden = false;
      el.textContent = e.message;
    } else fail(e);
  }
}
function subjectOptions() {
  return Object.entries(catalog.sections);
}
function tabs(items, current, setter) {
  return ui`<div class="tabs">${items.map(([v, n]) => button(n, () => setter(v), current === v)).join('')}</div>`;
}
function badge(v) {
  return ui`<span class="pill ${v === 'correct' || v === 'confirmed' || v === 'in_zone' ? 'correct' : v === 'incorrect' || v === 'outside' || v === 'rejected' ? 'incorrect' : 'unanswered'}">${esc(tx((v || 'not_checked').replaceAll('_', ' ')))}</span>`;
}
function table(headers, rows) {
  return ui`<div class="tablewrap"><table class="table"><thead><tr>${headers.map((x) => ui`<th>${esc(x)}</th>`).join('')}</tr></thead><tbody>${rows.join('') || ui`<tr><td colspan="${headers.length}" class="empty">No records yet.</td></tr>`}</tbody></table></div>`;
}
function tr(cells) {
  return ui`<tr>${cells.map((x) => ui`<td>${x}</td>`).join('')}</tr>`;
}
function metric(label, value, sub = '', action) {
  return ui`<div class="card ${action ? 'clickable' : ''}">${action ? button(label, action) : ui`<small>${esc(label)}</small>`}<div class="stat">${esc(value)}</div><small>${esc(sub)}</small></div>`;
}
async function toggleLanguage() {
  const fields = [...document.querySelectorAll('input[id],select[id],textarea[id]')].map((el) => ({
    id: el.id,
    value: el.value,
    checked: el.checked,
  }));
  window.ACI18n.setLanguage(window.ACI18n.language === 'ru' ? 'en' : 'ru');
  if (me) render();
  else await authView();
  for (const saved of fields) {
    const el = $(saved.id);
    if (el) {
      el.value = saved.value;
      if (el.type === 'checkbox') el.checked = saved.checked;
    }
  }
  $('connection').textContent = tx('AlgoClimb · Teacher workspace');
  $('languageToggle')?.focus({ preventScroll: true });
}
function languageButton() {
  return button(window.ACI18n?.language === 'ru' ? 'English' : 'Русский', toggleLanguage).replace(
    '<button ',
    '<button id="languageToggle" '
  );
}
function nav() {
  const items = [
    ['home', tx('Overview')],
    ['library', tx('Question library')],
    ['sessions', tx('My sessions')],
    ['analytics', tx('Analytics')],
    ['keys', tx('API keys')],
    ['requests', tx('Feedback & requests')],
  ];
  if (room) items.splice(2, 0, ['lobby', tx('Current session')]);
  if (me.role === 'admin') items.push(['admin', tx('Administration')]);
  return ui`<aside class="rail"><a class="brand" href="/workspace" data-home aria-label="AlgoClimb · Overview">Algo<em>Climb</em></a>${languageButton()}${items.map(([p, t]) => button(t, () => navigate(p), p === page)).join('')}<div class="profile">${esc(me.name)}<br>${esc(me.subject)}<br>${esc(me.role)} · ${Object.keys(catalog.sections).join(', ')}<br>${button(tx('Account & password'), editAccount)}${button(
    tx('Sign out'),
    async () => {
      await api('/logout', {});
      if (socket) socket.close();
      location.reload();
    }
  )}</div></aside>`;
}
function pruneActions() {
  const live = new Set(
    [...document.querySelectorAll('[data-action]')].map((el) => Number(el.dataset.action))
  );
  for (const id of events.keys()) if (!live.has(id)) events.delete(id);
}
function editAccount() {
  modal(
    tx('Account & password'),
    ui`${input('profileName', tx('Full name'), me.name)}${input('profileSubject', tx('Teaching subject / institution'), me.subject)}${input('oldPassword', tx('Current password'), '', 'password')}${input('newPassword', tx('New password · 10–256 characters'), '', 'password')}<p>Saving signs out other browsers and revokes your existing API keys.</p>${formError()}${button(
      tx('Save & update password'),
      () =>
        formTask(async () => {
          await api('/account', {
            name: $('profileName').value,
            subject: $('profileSubject').value,
            current_password: $('oldPassword').value,
            password: $('newPassword').value,
          });
          location.reload();
        }),
      true
    )}`
  );
}
function render() {
  if (!me) return;
  const scrolls = new Map(
    [...document.querySelectorAll('[data-preserve-scroll]')].map((el) => [
      el.dataset.preserveScroll,
      { top: el.scrollTop, left: el.scrollLeft },
    ])
  );
  const searchFocused = document.activeElement?.id === 'boardSearch';
  const searchPosition = searchFocused ? document.activeElement.selectionStart : null;
  document.body.classList.toggle('competition-expanded', boardExpanded && page === 'lobby');
  $('app').innerHTML =
    ui`<div class="shell">${nav()}<main class="main">${page !== 'home' ? uh('<div class="page-back">') + button(tx('← Back'), goBack) + uh('</div>') : ''}${({ home: homeView, library: libraryView, sessions: sessionsView, lobby: lobbyView, analytics: analyticsView, keys: keysView, requests: requestsView, admin: adminView }[page] || homeView)()}</main></div>`;
  for (const el of document.querySelectorAll('[data-preserve-scroll]')) {
    const saved = scrolls.get(el.dataset.preserveScroll);
    if (saved) {
      el.scrollTop = saved.top;
      el.scrollLeft = saved.left;
    }
  }
  if (searchFocused && $('boardSearch')) {
    const input = $('boardSearch');
    input.focus({ preventScroll: true });
    if (searchPosition !== null) input.setSelectionRange(searchPosition, searchPosition);
  }
  pruneActions();
}
async function navigate(p, remember = true) {
  const id = ++operation;
  if (p === 'sessions' || p === 'home' || p === 'analytics') {
    [history, rooms] = await Promise.all([api('/sessions'), api('/rooms')]);
  }
  if (p === 'library') mySets = await api('/sets').catch(() => []);
  if (p === 'keys') keys = await api('/keys');
  if (p === 'requests') requests = await api('/requests');
  if (p === 'admin') {
    [adminData, requests] = await Promise.all([api('/admin'), api('/requests')]);
  }
  if (id !== operation) return;
  if (remember && page !== p) rememberPage();
  page = p;
  render();
  window.scrollTo(0, 0);
}
async function refreshCatalog() {
  catalog = await api('/catalog');
}
function homeView() {
  return (
    heading(
      tx('Welcome, ') + me.name,
      tx('Prepare a class, teach and review results.'),
      button(tx('Create session'), configure, true)
    ) +
    ui`<div class="two"><section><h2>Available subjects</h2><div class="grid">${Object.entries(
      catalog.sections
    )
      .map(
        ([id, name]) =>
          ui`<div class="card"><span class="tag">${catalog.tasks.filter((t) => t.section === id).length} questions</span><div class="space"></div><h2>${esc(tx(name))}</h2><p>Shared sets and your teaching materials.</p>${button(
            tx('Browse sets'),
            () => {
              section = id;
              setFilter = '';
              navigate('library');
            }
          )}</div>`
      )
      .join(
        ''
      )}</div><div class="space"></div><h2>Recent sessions</h2>${historyTable(history.slice(0, 5))}</section><aside class="stack"><div class="card"><h2>Your materials</h2><p>Use a JSON bank once, or save a personal set for future classes.</p>${button(tx('Upload JSON'), upload)}</div><div class="card"><h2>Prepared & live rooms</h2>${
      rooms
        .filter((r) => r.status !== 'finished')
        .map(
          (r) =>
            ui`<p>${esc(r.title)} · ${esc(r.status)}<br>${button(tx('Open room'), () => openRoom(r.id))}</p>`
        )
        .join('') || uh('<p>No open rooms.</p>')
    }</div><div class="card"><h3>Need another subject?</h3>${button(tx('Request access'), newRequest)}</div></aside></div>`
  );
}
function historyTable(rows) {
  return table(
    [tx('Session / set'), tx('Date'), tx('Status'), tx('Winner'), ''],
    rows.map((s) =>
      tr([
        ui`<b>${esc(s.title || tx('Legacy session #') + s.id)}</b><br><small>${esc((s.sets || []).map((x) => x.name).join(', '))}</small>${
          s.repeat_of
            ? ui`<br><small>${esc(fill('Exact repeat of session #{n}', s.repeat_of))}</small>`
            : ''
        }`,
        esc(s.date),
        badge(s.status),
        esc(s.winner?.nick || '—'),
        button(tx('Report'), () => openReport(s.id)) +
          button(tx('Repeat'), () => repeatSession(s.id)),
      ])
    )
  );
}
function sessionsView() {
  return (
    heading(
      tx('My sessions'),
      tx('Your prepared rooms and saved results.'),
      button(tx('Create session'), configure, true)
    ) +
    ui`<div class="card"><h2>Open rooms</h2>${
      rooms
        .map(
          (r) =>
            ui`<p>${esc(r.title)} · ${esc(r.status)} · ${r.participants} participants ${
              button(tx('Open'), () => openRoom(r.id)) +
              (r.status !== 'running'
                ? button(tx('Close room'), () =>
                    confirmAction(
                      tx('Close this room? Saved results remain available.'),
                      async () => {
                        await api('/rooms/' + r.id + '/close', {});
                        if (room === r.id) {
                          room = null;
                          state = null;
                          if (socket) {
                            socket.onclose = null;
                            socket.close();
                          }
                        }
                        await navigate('sessions');
                      }
                    )
                  )
                : '')
            }</p>`
        )
        .join('') || uh('<p>No prepared sessions.</p>')
    }</div><div class="space"></div><div class="card">${historyTable(history)}</div>`
  );
}
function libraryItems() {
  return catalog.tasks.filter(
    (t) =>
      (!section || t.section === section) &&
      (!libraryType || t.type === libraryType) &&
      (!libraryLevel || String(t.level) === libraryLevel) &&
      (!librarySource || (t.set.startsWith('personal-') ? 'saved' : 'builtin') === librarySource) &&
      (!questionFilter ||
        (t.title + ' ' + t.prompt).toLowerCase().includes(questionFilter.toLowerCase()))
  );
}
const fill = (message, n) => tx(message).replace('{n}', n);
// Состав занятия по фактическому списку id: разделы, наборы и точное число вопросов.
function composition(ids) {
  const byId = new Map(catalog.tasks.map((t) => [t.id, t]));
  const unique = new Set(ids);
  const groups = new Map();
  let count = 0;
  for (const id of unique) {
    const t = byId.get(id);
    if (!t) continue;
    count++;
    if (!groups.has(t.section)) groups.set(t.section, new Map());
    const sets = groups.get(t.section);
    const entry = sets.get(t.set) || { name: t.setName, count: 0 };
    entry.count++;
    sets.set(t.set, entry);
  }
  return { count, missing: unique.size - count, groups };
}
function compositionList(c) {
  if (!c.count) return '';
  return ui`<ul class="composition">${[...c.groups]
    .map(
      ([id, sets]) =>
        ui`<li><b>${esc(tx(catalog.sections[id] || id))}</b>: ${[...sets.values()]
          .map((s) => ui`${esc(s.name)} (${s.count})`)
          .join(', ')}</li>`
    )
    .join('')}</ul>`;
}
function wholeBank() {
  return composition(catalog.tasks.map((t) => t.id));
}
function selectionSummary() {
  if (!picked.size)
    return ui`<p class="muted">${esc(tx('No questions selected yet. The selection is kept while you switch subjects and sets.'))}</p>`;
  const c = composition([...picked]);
  return ui`<p class="composition-total"><b>${esc(fill('{n} questions selected for the session', c.count))}</b></p>${compositionList(c)}${
    c.missing
      ? ui`<p class="error">${esc(fill('{n} selected questions are no longer available to your account and will not be started. Remove them to continue.', c.missing))}</p>`
      : ''
  }`;
}
function removeUnavailable(ids) {
  const known = new Set(catalog.tasks.map((t) => t.id));
  return ids.filter((id) => known.has(id));
}
function libraryView() {
  const items = libraryItems();
  const visible = items.filter((t) => !setFilter || t.set === setFilter);
  const sets = [...new Map(items.map((t) => [t.set, t])).values()];
  return (
    heading(
      tx('Question library'),
      tx('Subject → question set → questions. Topics removed.'),
      button(tx('New personal set'), newSet) + button(tx('Upload JSON'), upload)
    ) +
    ui`<div class="toolbar">${button(
      tx('All subjects'),
      () => {
        section = '';
        setFilter = '';
        render();
      },
      !section
    )}${Object.entries(catalog.sections)
      .map(([id, name]) =>
        button(
          tx(name),
          () => {
            section = id;
            setFilter = '';
            render();
          },
          section === id
        )
      )
      .join(
        ''
      )}</div><div class="card selection-panel"><div class="heading"><h2>Session selection</h2><div class="row">${
      composition([...picked]).missing
        ? button(tx('Remove unavailable questions'), () => {
            picked = new Set(removeUnavailable([...picked]));
            render();
          })
        : ''
    }${button(tx('Clear selection'), () => {
      picked.clear();
      render();
    })}${button(tx('Configure session'), configure, true)}</div></div><div id="selectionSummary" aria-live="polite">${selectionSummary()}</div></div><div class="toolbar"><input id="questionSearch" aria-label="Search question titles" placeholder="Search question titles" value="${esc(questionFilter)}"><span>${button(
      tx('Search'),
      () => {
        questionFilter = $('questionSearch').value;
        render();
      }
    )}</span>${button(tx('Clear search'), () => {
      questionFilter = '';
      render();
    })}</div><details class="setup-section" id="libraryAdvanced" ${advancedOpen ? 'open' : ''}><summary>Advanced filters</summary><div class="setup-grid"><div>${field(
      'libraryType',
      tx('Question type'),
      [
        ['', tx('All types')],
        ['choice', tx('Multiple choice')],
        ['graph', tx('Build graph')],
        ['order', tx('Traversal / ordering')],
        ['sort', tx('Sorting')],
        ['blank', tx('Fill blanks')],
      ],
      libraryType
    )}</div><div>${field(
      'libraryLevel',
      tx('Difficulty'),
      [
        ['', tx('All levels')],
        ['1', tx('Level 1')],
        ['2', tx('Level 2')],
        ['3', tx('Level 3')],
      ],
      libraryLevel
    )}</div><div>${field(
      'librarySource',
      tx('Source'),
      [
        ['', tx('All sources')],
        ['builtin', tx('Built-in bank')],
        ['saved', tx('Saved JSON sets')],
      ],
      librarySource
    )}</div></div>${button(tx('Apply filters'), () => {
      libraryType = $('libraryType').value;
      libraryLevel = $('libraryLevel').value;
      librarySource = $('librarySource').value;
      advancedOpen = true;
      render();
    })}${button(tx('Reset filters'), () => {
      libraryType = libraryLevel = librarySource = '';
      render();
    })}</details><div class="card"><h2>Question sets</h2>${table(
      [tx('Set'), tx('Subject'), tx('Questions'), ''],
      sets.map((t) =>
        tr([
          ui`<b>${esc(t.setName)}</b><br><small>${esc(t.set)}</small>`,
          esc(catalog.sections[t.section]),
          items.filter((x) => x.set === t.set).length,
          button(tx('Preview questions'), () => {
            setFilter = t.set;
            render();
          }) +
            button(
              tx('Select set'),
              () => {
                items.filter((x) => x.set === t.set).forEach((x) => picked.add(x.id));
                setFilter = t.set;
                render();
              },
              true
            ),
        ])
      )
    )}</div><div class="space"></div>${personalSets()}<div class="space"></div><div class="card"><div class="heading"><h2 id="selectionCount" aria-live="polite">Questions · ${picked.size} selected</h2></div><div class="toolbar"><span>${visible.length} matching questions</span><label for="randomCount">Random sample size</label><input id="randomCount" type="number" min="1" max="500" step="1" value="${randomSampleSize}">${button(tx('Preview random sample'), previewRandomSample)}</div>${table(
      [tx('Select'), tx('Question'), tx('Type'), tx('Level'), ''],
      visible.map((t) =>
        tr([
          ui`<input type="checkbox" aria-label="Select ${esc(t.title)}" data-pick="${esc(t.id)}" ${picked.has(t.id) ? 'checked' : ''}>`,
          esc(t.title),
          esc(t.type),
          t.level,
          button(tx('Preview'), () => questionPreview(t)),
        ])
      )
    )}</div>`
  );
}
document.addEventListener('change', (e) => {
  if (e.target.matches('[data-pick]')) {
    const id = e.target.dataset.pick;
    e.target.checked ? picked.add(id) : picked.delete(id);
    if ($('selectionCount'))
      $('selectionCount').textContent = tx('Questions · ') + picked.size + tx(' selected');
    if ($('selectionSummary')) $('selectionSummary').innerHTML = selectionSummary();
  }
});
function previewRandomSample() {
  const count = Number($('randomCount').value);
  const candidates = libraryItems().filter((t) => !setFilter || t.set === setFilter);
  if (!Number.isInteger(count) || count < 1 || count > 500)
    throw new Error(tx('Enter a whole sample size from 1 to 500.'));
  if (count > candidates.length)
    throw new Error(
      tx(
        'The sample is larger than the filtered question pool. Reduce the sample size or change filters.'
      )
    );
  randomSampleSize = count;
  const sample = [...candidates];
  for (let i = sample.length - 1; i > 0; i--) {
    const j = Math.floor(Math.random() * (i + 1));
    [sample[i], sample[j]] = [sample[j], sample[i]];
  }
  sample.length = count;
  const apply = (replace) => {
    const allowed = new Set(catalog.tasks.map((t) => t.id));
    if (sample.some((task) => !allowed.has(task.id)))
      throw new Error(
        tx('Some sampled questions are no longer available. Refresh the library and try again.')
      );
    const next = new Set(replace ? [] : picked);
    for (const task of sample) next.add(task.id);
    if (next.size > 500)
      throw new Error(tx('A session can contain at most 500 selected questions.'));
    picked = next;
    closeModal();
    render();
  };
  modal(
    tx('Random sample preview'),
    ui`<p>${count} questions from ${candidates.length} matching questions. Review before changing your selection.</p><ol>${sample.map((t) => ui`<li>${esc(t.title)}</li>`).join('')}</ol>${button(tx('Add to selection'), () => apply(false))}${button(tx('Replace selection'), () => apply(true), true)}`
  );
}
async function questionPreview(t) {
  modal(
    t.title,
    ui`<p>${esc(t.prompt)}</p><p>${esc(tx(t.type))} · Level ${t.level}</p>${button(
      tx('Add to selection'),
      () => {
        picked.add(t.id);
        closeModal();
        render();
      }
    )}`
  );
}
async function createRoom() {
  const r = await api('/rooms', {});
  return r.id;
}
function locationFailure(error) {
  const explanation = locationExplanation(error);
  return [1, 2, 3].includes(error?.code)
    ? explanation +
        ` [GEO_${error.code}; permission=${error.permission || 'unknown'}] ` +
        String(error.message || '').slice(0, 180)
    : explanation;
}
function locationExplanation(error) {
  if (error?.code === 1)
    return tx(
      'Location permission was denied. In Safari, allow Location for this website and enable Location Services in device settings. You can also switch off this check and confirm attendance manually.'
    );
  if (error?.code === 2)
    return tx(
      'The device could not determine your location. Check Location Services or try another device. Manual attendance is still available.'
    );
  if (error?.code === 3)
    return tx(
      'Location request timed out. Try again, or switch off the check and confirm attendance manually.'
    );
  return error?.message || tx('Location is unavailable. Try again or use manual attendance.');
}
function browserLocation() {
  if (!window.isSecureContext || !navigator.geolocation)
    return Promise.reject(new Error(tx('Location requires HTTPS and browser permission.')));
  if (
    document.permissionsPolicy?.allowsFeature('geolocation') === false ||
    document.featurePolicy?.allowsFeature('geolocation') === false
  )
    return Promise.reject(
      new Error(
        tx('This page blocks geolocation. Open the HTTPS site directly, outside embedded frames.')
      )
    );
  const attempt = (enableHighAccuracy, timeout, maximumAge) =>
    new Promise((resolve, reject) =>
      navigator.geolocation.getCurrentPosition(resolve, reject, {
        enableHighAccuracy,
        timeout,
        maximumAge,
      })
    );
  // Indoor GPS can fail even after permission was granted. Retry using the
  // device's normal provider; reported accuracy still controls attendance.
  return attempt(true, 20000, 0)
    .catch((error) => {
      if (error?.code !== 2 && error?.code !== 3) throw error;
      return attempt(false, 30000, 30000);
    })
    .catch(async (error) => {
      let permission = 'unknown';
      try {
        permission = (await navigator.permissions.query({ name: 'geolocation' })).state;
      } catch (_) {
        /* Optional API: Safari versions may not support querying it. */
      }
      throw { code: error.code, message: error.message, permission };
    });
}
async function configure(selection) {
  const timeTypes = [
    ['choice', tx('Multiple choice')],
    ['graph', tx('Build graph')],
    ['order', tx('Traversal / ordering')],
    ['sort', tx('Sorting')],
    ['blank', tx('Fill blanks')],
  ];
  const prep = state?.session?.status === 'lobby' ? state.session.preparation || {} : {};
  const savedLimits = prep.timeLimits || {};
  const taskIds = Array.isArray(selection)
    ? selection
    : picked.size
      ? [...picked]
      : prep.taskIds || [];
  const importId = pendingImport || prep.importId || null;
  const comp = composition(taskIds);
  const bank = wholeBank();
  const empty = !importId && !taskIds.length;
  // Итог показывает ровно то, что уйдёт на сервер; пустой выбор не превращается в «весь банк» молча.
  const repeatOf = pendingImport ? pendingRepeat : prep.repeatOf && prep;
  const summary = repeatOf
    ? repeatSummary(repeatOf.repeatOf, repeatOf.importCount)
    : importId
      ? ui`<strong>${esc(tx('One-session JSON bank'))}</strong><span>${esc(tx('Separate bank · used for this session only'))}</span>`
      : empty
        ? ui`<strong>${esc(tx('No questions selected'))}</strong><span>${esc(tx('Choose a set in the library. A session never falls back to the whole bank on its own.'))}</span><div class="row">${button(
            tx('Back to library'),
            async () => {
              closeModal();
              await navigate('library');
            }
          )}</div>${
            bank.count
              ? ui`<label class="checkrow"><input type="checkbox" id="useAllBank" ${prep.allBank && !Array.isArray(selection) ? 'checked' : ''}> ${esc(fill('Use all {n} permitted questions', bank.count))}</label>${compositionList(bank)}`
              : ui`<span>${esc(tx('Your permitted library has no questions yet.'))}</span>`
          }`
        : ui`<strong>${esc(fill('{n} questions will be shown to students', comp.count))}</strong>${compositionList(comp)}${
            comp.missing
              ? ui`<p class="error">${esc(fill('{n} selected questions are no longer available to your account and will not be started. Remove them to continue.', comp.missing))}</p><div class="row">${button(
                  tx('Remove unavailable questions'),
                  async () => {
                    const kept = removeUnavailable(taskIds);
                    picked = new Set(kept);
                    closeModal();
                    if (page === 'library') render();
                    await configure(kept);
                  }
                )}</div>`
              : ''
          }<span>${esc(tx('Your library stays unchanged'))}</span>`;
  let reading;
  const radiusValue = () => {
    const radius = Number($('geoRadius').value);
    if (!Number.isFinite(radius) || radius < 50 || radius > 5000)
      throw new Error(tx('Choose an attendance radius from 50 to 5000 meters.'));
    return radius;
  };
  const checkLocation = async () => {
    const status = $('geoStatus');
    const error = $('formError');
    if (error) {
      error.hidden = true;
      error.textContent = '';
    }
    try {
      radiusValue();
      status.className = 'muted';
      status.textContent = tx('Requesting your location… Allow the browser prompt.');
      const position = await browserLocation();
      if (!status.isConnected) return;
      const { latitude, longitude, accuracy } = position.coords;
      if (
        ![latitude, longitude, accuracy].every(Number.isFinite) ||
        accuracy < 0 ||
        accuracy > 100000 ||
        Math.abs(latitude) > 90 ||
        Math.abs(longitude) > 180
      )
        throw new Error(tx('The device returned an invalid location. Try again.'));
      const radius = radiusValue();
      reading = { latitude, longitude, accuracy, at: Date.now() };
      if (accuracy > radius)
        throw new Error(
          tx(
            'Your location is less precise than the radius. Increase the radius or try another device.'
          )
        );
      status.textContent =
        tx('Location ready. Accuracy: ±') +
        Math.ceil(accuracy) +
        tx(' m. Radius: ') +
        radius +
        tx(' m.');
      return { latitude, longitude, accuracy, radius };
    } catch (error) {
      if (status.isConnected) {
        status.className = 'error';
        status.textContent = locationFailure(error);
      }
      throw new Error(locationFailure(error));
    }
  };
  const configuredGeo =
    state?.session?.status === 'lobby' && state.session.attendanceSettings?.enabled
      ? state.session.attendanceSettings
      : null;
  modal(
    tx('Prepare session'),
    ui`<p class="muted">Prepare your classroom, then invite students. The quiz starts only when you press Start in the lobby.</p><div class="session-summary" id="sessionSummary">${summary}</div><section class="setup-section"><h3>1 · Class details</h3><div class="setup-grid"><div>${input('sessionTitle', tx('Session title'), prep.title || (pendingImport && pendingRepeat?.title) || tx('Class · ') + new Date().toLocaleDateString())}</div><div>${input('classGroup', tx('Group / cohort number'), prep.stream || '1', 'number')}</div></div>${field(
      'revealMode',
      tx('Show answer correctness'),
      [
        ['after', tx('After session ends')],
        ['immediate', tx('After each answer')],
        ['teacher', tx('Teacher only')],
      ],
      state?.session?.status === 'lobby' ? state.session.reveal || 'after' : 'after'
    )}</section><details class="setup-section"><summary>2 · Time per question type (optional)</summary><p class="muted">Seconds per question, from 5 to 3600. Leave blank to keep the question’s own time limit or the platform default. A value here overrides it for this session only.</p><div class="setup-grid">${timeTypes.map(([type, label]) => uh('<div>') + input('time-' + type, label + tx(' · seconds'), savedLimits[type] ?? '', 'number').replace(' required>', ' min="5" max="3600" step="1" placeholder="Default">') + uh('</div>')).join('')}</div></details><section class="setup-section"><h3>3 · Attendance (optional)</h3><label class="checkrow" for="geoEnabled"><input type="checkbox" id="geoEnabled" aria-describedby="geoHelp"> Check attendance by location</label><p class="muted" id="geoHelp">Optional. Your browser determines the class center; students are checked against the selected radius. You can always confirm attendance manually.</p><div id="geoOptions" hidden>${input('geoRadius', tx('Attendance radius (meters)'), configuredGeo?.radius || '200', 'number').replace(' required>', ' min="50" max="5000" step="1">')}<p class="muted">Check your position while you are in the classroom. Allow location access in Safari and in your device settings.</p>${button(tx('Check my location'), () => formTask(checkLocation))}<p id="geoStatus" class="muted" role="status" aria-live="polite">Location will be requested when you check it or open the lobby.</p></div></section><div class="setup-actions">${formError()}<p class="muted">You can review these settings before starting.</p>${button(
      tx('Open lobby'),
      () =>
        formTask(async () => {
          const allBank = empty && $('useAllBank')?.checked === true;
          if (empty && !allBank)
            throw new Error(
              tx('Choose a question set or explicitly confirm using the whole permitted bank.')
            );
          if (comp.missing)
            throw new Error(tx('Remove the unavailable questions before opening the lobby.'));
          if (!importId) {
            // Права могли измениться, пока диалог был открыт: сверяем состав со свежим каталогом.
            await refreshCatalog();
            const fresh = allBank ? wholeBank() : composition(taskIds);
            if (fresh.missing || fresh.count !== (allBank ? bank.count : comp.count)) {
              closeModal();
              if (page === 'library') render();
              await configure(taskIds);
              throw new Error(
                tx('Your permitted library changed. Review the updated composition and try again.')
              );
            }
          }
          const timeLimits = {};
          for (const [type, label] of timeTypes) {
            const raw = $('time-' + type).value.trim();
            if (!raw) continue;
            const seconds = Number(raw);
            if (!Number.isInteger(seconds) || seconds < 5 || seconds > 3600)
              throw new Error(label + tx(': enter whole seconds from 5 to 3600 or leave blank.'));
            timeLimits[type] = seconds;
          }
          if ($('geoEnabled').checked) {
            radiusValue();
            if (!reading || Date.now() - reading.at > 60000) await checkLocation();
            if (!$('geoEnabled')?.checked) return;
            const radius = radiusValue();
            if (!reading || reading.accuracy > radius)
              throw new Error(
                tx(
                  'Your location is less precise than the radius. Increase the radius or try another device.'
                )
              );
            geo = {
              latitude: reading.latitude,
              longitude: reading.longitude,
              accuracy: reading.accuracy,
              radius,
            };
          } else geo = null;
          const title = $('sessionTitle').value;
          const group = Number($('classGroup').value);
          const reveal = $('revealMode').value;
          // Комнату разового банка и точного повтора уже создал сервер: банк привязан к ней.
          if (!room || (!pendingImport && state?.session.status !== 'lobby'))
            room = await createRoom();
          await api('/rooms/' + room + '/settings', {
            title,
            reveal,
            geo,
            taskIds,
            importId,
            allBank,
            stream: group,
            timeLimits,
          });
          const prep = {
            title,
            taskIds,
            stream: group,
            importId,
            allBank,
            timeLimits,
          };
          if (repeatOf) {
            prep.repeatOf = repeatOf.repeatOf;
            prep.importCount = repeatOf.importCount;
          }
          localStorage.setItem('ac.prep.' + room, JSON.stringify(prep));
          closeModal();
          await openRoom(room);
        }),
      true
    )}</div>`,
    'session-setup'
  );
  $('geoRadius').addEventListener('input', () => {
    $('geoStatus').textContent = tx(
      'Radius changed. Check your location before opening the lobby.'
    );
  });
  $('geoEnabled').checked = Boolean(configuredGeo);
  $('geoOptions').hidden = !configuredGeo;
  $('geoEnabled').addEventListener('change', () => {
    $('geoOptions').hidden = !$('geoEnabled').checked;
    if (!$('geoEnabled').checked) {
      reading = null;
      $('formError').hidden = true;
    }
  });
}
const TYPE_NAMES = [
  ['choice', 'Multiple choice'],
  ['graph', 'Build graph'],
  ['order', 'Traversal / ordering'],
  ['sort', 'Sorting'],
  ['blank', 'Fill blanks'],
];
const GRAPH_KINDS = [
  'anyCycle',
  'anyPath',
  'anyTree',
  'anyComplete',
  'anyCompleteBipartite',
  'anyComponents',
  'anyBinaryTree',
  'anyCycleChord',
  'anyEulerian',
  'anyStar',
  'anyForest',
  'anyRegular',
];
let editorSet = null;
let editorTask = null;
function personalSets() {
  const own = mySets.filter((x) => x.editable || x.visibility === 'personal');
  const shared = mySets.filter((x) => !own.includes(x));
  const rows = [...own, ...shared].map((x) =>
    tr([
      ui`<b>${esc(x.title)}</b><br><small>${esc(x.id)}</small>`,
      esc(tx(catalog.sections[x.section] || x.section)),
      esc(tx(x.visibility === 'shared' ? 'Published for teachers' : 'Personal draft')),
      ui`${x.active} ${esc(tx('active'))} · ${x.archived} ${esc(tx('archived'))} · v${x.revision}`,
      x.editable
        ? button(tx('Edit questions'), () => openSetEditor(x.id))
        : button(tx('Duplicate as personal draft'), () => duplicateSet(x)),
    ])
  );
  return ui`<div class="card" id="personalSets"><h2>My personal sets</h2><p class="muted">${esc(tx('Drafts are visible only to you. Publishing for all teachers needs administrator approval; published sets become read-only.'))}</p>${table(
    [tx('Set'), tx('Subject'), tx('Visibility'), tx('Questions'), ''],
    rows
  )}</div>`;
}
async function refreshSets() {
  [mySets] = await Promise.all([api('/sets'), refreshCatalog()]);
}
async function newSet() {
  modal(
    tx('New personal set'),
    ui`${input('setTitle', tx('Set / session title'))}${field('setSubject', tx('Subject'), subjectOptions(), section || subjectOptions()[0]?.[0])}${formError()}${button(
      tx('Create set'),
      () =>
        formTask(async () => {
          const r = await api('/sets', {
            title: $('setTitle').value,
            section: $('setSubject').value,
          });
          await refreshSets();
          closeModal();
          render();
          await openSetEditor(r.set_id);
        }),
      true
    )}`
  );
}
async function duplicateSet(x) {
  const r = await api('/sets/' + encodeURIComponent(x.id) + '/duplicate', {});
  await refreshSets();
  render();
  toast(fill('{n} questions copied to a personal draft.', r.count));
}
async function openSetEditor(id) {
  editorSet = await api('/sets/' + encodeURIComponent(id));
  drawSetEditor();
}
function drawSetEditor() {
  const set = editorSet;
  const lock = !set.editable;
  modal(
    set.title,
    ui`<p class="muted">${esc(tx(catalog.sections[set.section] || set.section))} · ${esc(tx(set.visibility === 'shared' ? 'Published for teachers' : 'Personal draft'))} · v${set.revision}</p>${
      set.publishPending
        ? ui`<p class="error">${esc(tx('A publication request for this set is pending. Wait for the decision.'))}</p>`
        : ''
    }${table(
      [tx('Question'), tx('Type'), tx('Version'), ''],
      set.tasks.map((t) =>
        tr([
          ui`${esc(t.title)}${t.archived ? ui` <span class="pill unanswered">${esc(tx('archived'))}</span>` : ''}`,
          esc(tx(TYPE_NAMES.find((x) => x[0] === t.type)?.[1] || t.type)),
          'v' + (t.version || 1),
          lock
            ? ''
            : t.archived
              ? button(tx('Restore'), () => archiveTask(t, false))
              : button(tx('Edit'), () => openTaskForm(t)) +
                button(tx('Archive'), () => confirmArchive(t)),
        ])
      )
    )}<div class="space"></div>${
      lock
        ? ''
        : button(tx('Add question'), () => openTaskForm(null), true) +
          button(tx('Request publication'), requestPublication)
    }`,
    'task-editor'
  );
}
function confirmArchive(t) {
  modal(
    tx('Archive this question?'),
    ui`<p>${esc(t.title)}</p><p>${esc(tx('It disappears from new session selection. Past sessions and reports keep the version that was used.'))}</p>${button(
      tx('Archive'),
      () => archiveTask(t, true),
      true
    )}`,
    'task-editor'
  );
}
async function archiveTask(t, archived) {
  try {
    await api(
      '/sets/' +
        encodeURIComponent(editorSet.id) +
        '/tasks/' +
        encodeURIComponent(t.id) +
        '/archive',
      { base_version: t.version || 1, archived }
    );
  } catch (e) {
    await reloadEditor();
    throw e;
  }
  await reloadEditor();
  toast(tx(archived ? 'Question archived.' : 'Question restored.'));
}
async function reloadEditor() {
  closeModal();
  await refreshSets();
  render();
  await openSetEditor(editorSet.id);
}
async function requestPublication() {
  modal(
    tx('Request publication'),
    ui`<p>${esc(tx('The administrator reviews the set as it is now. It stays locked while the request is pending and becomes read-only when approved.'))}</p><label for="publishMessage">${esc(tx('Message'))}</label><textarea id="publishMessage" class="full" rows="3"></textarea>${formError()}${button(
      tx('Send request'),
      () =>
        formTask(async () => {
          await api('/requests', {
            kind: 'publish',
            set_id: editorSet.id,
            message: $('publishMessage').value,
          });
          closeModal();
          await refreshSets();
          render();
          toast(tx('Publication request sent.'));
        }),
      true
    )}`
  );
}
const lines = (v) =>
  String(v || '')
    .split('\n')
    .map((x) => x.trim())
    .filter(Boolean);
const words = (v) =>
  String(v || '')
    .split(/[\s,]+/)
    .filter(Boolean);
function parseEdges(v, weighted) {
  return lines(v).map((line) => {
    const p = line.split(/\s+/);
    return weighted && p.length > 2 ? [p[0], p[1], Number(p[2])] : p.slice(0, 2).concat(p.slice(2));
  });
}
const edgeText = (edges) => (edges || []).map((e) => e.join(' ')).join('\n');
function formValue(id) {
  return $(id) ? $(id).value : '';
}
// Collects the form into the same JSON format that the importer and the bank use.
function taskFromForm() {
  const type = formValue('taskType');
  const task = {
    type,
    title: formValue('taskTitle').trim(),
    prompt: formValue('taskPrompt').trim(),
    level: Number(formValue('taskLevel')),
  };
  if (formValue('taskHint').trim()) task.hint = formValue('taskHint').trim();
  if (type === 'choice') {
    task.options = lines(formValue('choiceOptions'));
    task.answer = Number(formValue('choiceAnswer')) - 1;
  } else if (type === 'graph') {
    task.nodes = words(formValue('graphNodes'));
    const mode = formValue('graphMode');
    if (mode === 'required') task.requiredEdges = parseEdges(formValue('graphEdges'), false);
    else if (mode === 'weighted') {
      task.weighted = true;
      task.refEdges = parseEdges(formValue('graphEdges'), true);
    } else {
      task.graphKind = formValue('graphKind');
      if (formValue('graphArg')) task.graphArg = Number(formValue('graphArg'));
      task.example = parseEdges(formValue('graphExample'), false);
    }
  } else if (type === 'order') {
    task.nodes = words(formValue('orderNodes'));
    task.edges = parseEdges(formValue('orderEdges'), false);
    task.start = formValue('orderStart').trim();
    task.mode = formValue('orderMode');
  } else if (type === 'sort') {
    task.array = words(formValue('sortArray')).map(Number);
    task.algo = formValue('sortAlgo');
    task.steps = Number(formValue('sortSteps'));
  } else if (type === 'blank') {
    task.template = formValue('blankTemplate');
    task.blanks = lines(formValue('blankAnswers')).map((line) => {
      const [answer, alts, options] = line.split('|').map((x) => x.trim());
      const blank = { answer };
      const a = (alts || '')
        .split(',')
        .map((x) => x.trim())
        .filter(Boolean);
      const o = (options || '')
        .split(',')
        .map((x) => x.trim())
        .filter(Boolean);
      if (a.length) blank.alts = a;
      if (o.length) blank.options = o;
      return blank;
    });
  }
  return task;
}
function typeFields(t, type) {
  const g = t.weighted
    ? 'weighted'
    : t.requiredEdges
      ? 'required'
      : t.graphKind
        ? 'property'
        : 'required';
  if (type === 'choice')
    return ui`<label for="choiceOptions">${esc(tx('Options, one per line'))}</label><textarea id="choiceOptions" class="full" rows="4">${esc((t.options || []).join('\n'))}</textarea>${input('choiceAnswer', tx('Correct option number (1 = first)'), (t.answer ?? 0) + 1, 'number')}`;
  if (type === 'graph')
    return ui`${input('graphNodes', tx('Vertices, separated by spaces'), (t.nodes || []).join(' '))}${field(
      'graphMode',
      tx('Answer mode'),
      [
        ['required', tx('Exact edges')],
        ['weighted', tx('Minimum spanning tree (weighted)')],
        ['property', tx('Any graph with a property')],
      ],
      g
    )}<label for="graphEdges">${esc(tx('Edges for exact/weighted modes: "A B" or "A B 3" per line'))}</label><textarea id="graphEdges" class="full" rows="4">${esc(edgeText(t.weighted ? t.refEdges : t.requiredEdges))}</textarea>${field(
      'graphKind',
      tx('Property'),
      GRAPH_KINDS.map((k) => [k, k]),
      t.graphKind || GRAPH_KINDS[0]
    )}<label for="graphArg">${esc(tx('Property number (components, forest or regular degree)'))}</label><input id="graphArg" class="full" type="number" value="${esc(t.graphArg ?? '')}"><label for="graphExample">${esc(tx('Example edges satisfying the property (checked on save)'))}</label><textarea id="graphExample" class="full" rows="3">${esc(edgeText(t.example))}</textarea>`;
  if (type === 'order')
    return ui`${input('orderNodes', tx('Vertices, separated by spaces'), (t.nodes || []).join(' '))}<label for="orderEdges">${esc(tx('Edges, "A B" per line'))}</label><textarea id="orderEdges" class="full" rows="4">${esc(edgeText(t.edges))}</textarea>${input('orderStart', tx('Start vertex'), t.start || '')}${field(
      'orderMode',
      tx('Traversal'),
      [
        ['bfs', 'BFS'],
        ['dfs', 'DFS'],
      ],
      t.mode || 'bfs'
    )}`;
  if (type === 'sort')
    return ui`${input('sortArray', tx('Numbers, separated by spaces'), (t.array || []).join(' '))}${field(
      'sortAlgo',
      tx('Algorithm'),
      [
        ['bubble', tx('Bubble sort')],
        ['insertion', tx('Insertion sort')],
      ],
      t.algo || 'bubble'
    )}${input('sortSteps', tx('Steps shown to the student'), t.steps ?? 1, 'number')}`;
  return ui`<label for="blankTemplate">${esc(tx('Text with ___ for each blank'))}</label><textarea id="blankTemplate" class="full" rows="3">${esc(t.template || '')}</textarea><label for="blankAnswers">${esc(tx('One line per blank: answer | alternative, alternative | dropdown option, option'))}</label><textarea id="blankAnswers" class="full" rows="4">${esc(
    (t.blanks || [])
      .map((b) =>
        [b.answer, (b.alts || []).join(', '), (b.options || []).join(', ')]
          .join(' | ')
          .replace(/( \| )+$/, '')
      )
      .join('\n')
  )}</textarea>`;
}
function drawTypeFields(t) {
  $('typeFields').innerHTML = typeFields(t, $('taskType').value);
}
function openTaskForm(task) {
  editorTask = task;
  const t = task || { type: 'choice', level: 1 };
  modal(
    tx(task ? 'Edit question' : 'New question'),
    ui`<div class="editor-grid"><div>${field(
      'taskType',
      tx('Question type'),
      TYPE_NAMES.map(([v, n]) => [v, tx(n)]),
      t.type
    )}${input('taskTitle', tx('Title'), t.title || '')}<label for="taskPrompt">${esc(tx('Question text'))}</label><textarea id="taskPrompt" class="full" rows="4" required>${esc(t.prompt || '')}</textarea>${field(
      'taskLevel',
      tx('Difficulty'),
      [
        ['1', tx('Level 1')],
        ['2', tx('Level 2')],
        ['3', tx('Level 3')],
      ],
      String(t.level || 1)
    )}<label for="taskHint">${esc(tx('Hint (optional)'))}</label><input id="taskHint" class="full" value="${esc(t.hint || '')}"><div id="typeFields">${typeFields(t, t.type)}</div></div><div><div id="taskPreview" class="card" aria-live="polite"><p class="muted">${esc(tx('Check the question to see what students will see and to verify the answer key.'))}</p></div></div></div>${formError()}<div class="row">${button(tx('Check & preview'), () => formTask(checkTask))}${button(tx('Save question'), () => formTask(saveTask), true)}</div>`,
    'task-editor'
  );
  $('taskType').addEventListener('change', () => drawTypeFields({}));
}
function previewHtml(r) {
  const s = r.student;
  let body = '';
  if (s.type === 'choice')
    body = ui`<ol class="preview-options">${s.options.map((o) => ui`<li>${esc(o)}</li>`).join('')}</ol>`;
  else if (s.type === 'graph')
    body = ui`<p>${esc(tx('Vertices'))}: <b>${esc(s.nodes.join(', '))}</b></p>${s.weighted ? ui`<p>${esc(tx('Weighted edges'))}: ${esc(s.refEdges.map((e) => e.join('–')).join(', '))}</p>` : ''}<p class="muted">${esc(tx('The student draws the graph on these vertices.'))}</p>`;
  else if (s.type === 'order')
    body = ui`<p>${esc(s.mode.toUpperCase())} · ${esc(tx('start'))} <b>${esc(s.start)}</b></p><p>${esc(tx('Edges'))}: ${esc(s.edges.map((e) => e.join('–')).join(', '))}</p>`;
  else if (s.type === 'sort')
    body = ui`<p>${esc(s.array.join(', '))}</p><p>${esc(tx(s.algo === 'insertion' ? 'Insertion sort' : 'Bubble sort'))} · ${s.steps}</p>`;
  else {
    let i = 0;
    body = ui`<p class="blank-preview">${esc(s.template).replaceAll('___', () => {
      const b = s.blanks[i++] || {};
      return b.options
        ? ui`<select disabled>${b.options.map((o) => ui`<option>${esc(o)}</option>`).join('')}</select>`
        : '<input disabled size="8">';
    })}</p>`;
  }
  return ui`<h3>${esc(s.title)}</h3><p>${esc(s.prompt)}</p>${body}<div class="answerbox correct"><small>${esc(tx('Answer key (teacher only)'))}</small><p>${esc(r.answer)}</p></div><p class="pill correct">${esc(tx('Reference answer accepted by the grader'))}</p>`;
}
async function checkTask() {
  const r = await api('/tasks/check', { task: taskFromForm() });
  $('formError').hidden = true;
  $('taskPreview').innerHTML = previewHtml(r);
}
async function saveTask() {
  const task = taskFromForm();
  const base = '/sets/' + encodeURIComponent(editorSet.id) + '/tasks';
  try {
    await api(
      editorTask ? base + '/' + encodeURIComponent(editorTask.id) : base,
      editorTask ? { task, base_version: editorTask.version || 1 } : { task }
    );
  } catch (e) {
    if (/changed elsewhere|archived|pending/.test(e.message) || /изменён/.test(e.message)) {
      const message = e.message;
      await reloadEditor();
      toast(message);
      return;
    }
    throw e;
  }
  await reloadEditor();
  toast(tx('Question saved.'));
}
async function upload() {
  modal(
    tx('Import questions'),
    ui`${input('bankTitle', tx('Set / session title'))}${field('bankSubject', tx('Subject'), subjectOptions(), section || subjectOptions()[0]?.[0])}${field(
      'bankMode',
      tx('Keep this bank'),
      [
        ['once', tx('One session only')],
        ['permanent', tx('Save to my personal library')],
      ],
      'once'
    )}<section class="setup-section"><h3>JSON examples</h3><p>Download a ready-to-import Russian DB bank with 20 questions. This public sample includes correct answers. Select DB when importing it; downloading does not change your library.</p><p><a id="bankExampleDownload" href="/examples/db-basics.ru.json" download="algoclimb-db-example.ru.json">Download DB example · 20 questions</a></p><details><summary>Show JSON structure</summary><p>A bank is an array of question objects. For multiple choice, answer is the correct option index starting at 0. This preview shows the first question; the downloadable file contains all 20.</p><pre id="bankExamplePreview" aria-live="polite">Loading example…</pre></details></section><label for="bankFile">JSON file · maximum 2 MiB</label><input id="bankFile" type="file" accept=".json">${formError()}<p>Questions are validated before import. Permanent sets are personal; sharing requires administrator approval.</p>${button(
      tx('Validate & import'),
      () =>
        formTask(async () => {
          const f = $('bankFile').files[0];
          if (!f || f.size > 2 * 1024 * 1024)
            throw new Error(tx('Choose a JSON file no larger than 2 MiB.'));
          const raw = JSON.parse(await f.text());
          const mode = $('bankMode').value;
          const r = await api('/import', {
            title: $('bankTitle').value,
            section: $('bankSubject').value,
            mode,
            tasks: Array.isArray(raw) ? raw : raw.tasks,
          });
          closeModal();
          if (mode === 'once') {
            room = r.room;
            pendingImport = r.import_id;
            pendingRepeat = null;
            await configure();
          } else {
            await refreshCatalog();
            await navigate('library');
            toast(r.count + ' questions saved.');
          }
        }),
      true
    )}`
  );
  const preview = $('bankExamplePreview');
  const controller = new AbortController();
  const timeout = setTimeout(() => controller.abort(), 5000);
  try {
    const response = await fetch('/examples/db-basics.ru.json', { signal: controller.signal });
    if (!response.ok) throw new Error('Example unavailable');
    const tasks = await response.json();
    if (preview.isConnected) preview.textContent = JSON.stringify(tasks.slice(0, 1), null, 2);
  } catch {
    if (preview.isConnected)
      preview.textContent = tx(
        'Could not load the preview. Use the download link or reopen this dialog.'
      );
  } finally {
    clearTimeout(timeout);
  }
}
async function openRoom(id, remember = true) {
  if (remember && (page !== 'lobby' || room !== id)) rememberPage();
  if (room !== id) {
    boardQuery = '';
    boardCheckpoint = null;
    boardTopOnly = false;
    boardFocus = null;
    boardExpanded = false;
  }
  room = id;
  state = null;
  socketLost = false;
  answerRound = null;
  pendingImport = null;
  pendingRepeat = null;
  if (socket) {
    socket.onclose = null;
    socket.close();
  }
  connectRoom();
  page = 'lobby';
  render();
}
function connectRoom() {
  clearTimeout(reconnectTimer);
  const currentRoom = room;
  socket = new WebSocket(
    ui`${location.protocol === 'https:' ? 'wss' : 'ws'}://${location.host}/teacher?room=${encodeURIComponent(room)}`
  );
  const ws = socket;
  ws.onopen = () => {
    retry = 0;
    $('connection').textContent = tx('Connected · changes are saved on the server');
  };
  ws.onmessage = (e) => {
    if (socket !== ws) return;
    const m = JSON.parse(e.data);
    if (m.type === 'state') {
      if (Number.isFinite(m.serverTime)) clockOffset = m.serverTime - Date.now();
      socketLost = false;
      state = { ...state, ...m };
      if (page === 'lobby') render();
    }
    if (m.type === 'startRejected') toast(tx(m.error));
  };
  ws.onclose = (e) => {
    if (socket !== ws || room !== currentRoom) return;
    if (e.code === 1008) {
      $('connection').textContent = tx('Access revoked or session expired. Sign in again.');
      return;
    }
    $('connection').textContent = tx('Reconnecting… Your class continues on the server.');
    socketLost = true;
    if (page === 'lobby' && state) render();
    reconnectTimer = setTimeout(connectRoom, Math.min(10000, 500 * 2 ** Math.min(retry++, 5)));
  };
}
function send(command) {
  if (!socket || socket.readyState !== WebSocket.OPEN)
    throw new Error(tx('Reconnecting. Wait for the connection to restore.'));
  socket.send(JSON.stringify(command));
}
let boardQuery = '',
  boardCheckpoint = null,
  boardTopOnly = false,
  boardExpanded = false,
  boardFocus = null,
  boardMode = 'mountain';
function boardAction(fn) {
  return registerAction(fn);
}
function boardProgress(s, total) {
  return Math.max(0, Math.min(total, Number(s.correct) || 0));
}
function boardPoint(progress) {
  return {
    x: 64 + progress * 860,
    y: 312 - progress * 248 + 18 * Math.sin(progress * Math.PI * 2),
  };
}
function competitionBoard() {
  const all = state.leaderboard || [],
    total = Math.max(1, Number(state.roundTotal) || Number(state.session.total) || 1);
  const bucketWidth = Math.max(1, Math.ceil(total / 30));
  const checkpointFor = (s) => Math.floor(boardProgress(s, total) / bucketWidth) * bucketWidth;
  const checkpointLabel = (step) =>
    bucketWidth === 1 ? String(step) : ui`${step}–${Math.min(total, step + bucketWidth - 1)}`;
  const filtered = all.filter(
    (s) =>
      (!boardTopOnly || s.rank <= 10) &&
      (boardCheckpoint === null || checkpointFor(s) === boardCheckpoint) &&
      String(s.nick).toLocaleLowerCase().includes(boardQuery.toLocaleLowerCase())
  );
  const focused = all.find((s) => s.nick === boardFocus) || all[0];
  const groups = new Map();
  for (const s of all) {
    const step = checkpointFor(s);
    if (!groups.has(step)) groups.set(step, []);
    groups.get(step).push(s);
  }
  const route = Array.from({ length: 101 }, (_, i) => {
    const p = boardPoint(i / 100);
    return ui`${p.x},${p.y}`;
  }).join(' ');
  const spacing = Math.max(1, Math.ceil(total / 10));
  const markers = [...groups]
    .map(([step, people]) => {
      const p = boardPoint((step + Math.min(total, step + bucketWidth - 1)) / 2 / total),
        selected = step === boardCheckpoint,
        active = focused && people.some((s) => s.nick === focused.nick);
      return ui`<g class="climb-marker ${selected ? 'selected' : ''} ${active ? 'focused' : ''}" role="button" tabindex="0" data-action="${boardAction(
        () => {
          boardCheckpoint = boardCheckpoint === step ? null : step;
          render();
        }
      )}" data-checkpoint="${step}" aria-label="${checkpointLabel(step)} correct answers: ${people.length} participants. Filter leaderboard"><title>${checkpointLabel(step)}/${total} correct · ${people.length} participants</title>${active ? ui`<circle cx="${p.x}" cy="${p.y}" r="23" class="climb-halo"/>` : ''}<circle cx="${p.x}" cy="${p.y}" r="16"/><text x="${p.x}" y="${p.y + 5}" text-anchor="middle">${people.length}</text></g>`;
    })
    .join('');
  const ticks = Array.from({ length: total + 1 }, (_, step) => {
    if (step % spacing !== 0 && step !== total) return '';
    const p = boardPoint(step / total);
    return ui`<circle cx="${p.x}" cy="${p.y}" r="4" fill="#849caf"/><text class="climb-tick" x="${p.x}" y="${p.y + 42}" text-anchor="middle">${step === total ? tx('Finish · ') + total : step === 0 ? tx('Start · 0') : step}</text>`;
  }).join('');
  return ui`<section class="card competition-board ${boardExpanded ? 'board-expanded' : ''}" aria-label="Class climb"><header class="board-heading"><div><span class="board-eyebrow">${state.session.status === 'finished' ? tx('FINAL RESULTS') : state.paused ? tx('PAUSED CLASSROOM') : tx('LIVE CLASSROOM')} · ${all.length} ${all.length === 1 ? tx('CLIMBER') : tx('CLIMBERS')}</span><h2>Class climb</h2><p>Correct answers move you toward the summit. ${all.length ? ui`${Math.max(...all.map((s) => boardProgress(s, total)))}/${total} is the furthest checkpoint.` : tx('Waiting for the first participant.')}</p></div><div class="row">${button(
    boardMode === 'mountain' ? tx('Leaderboard only') : tx('Show mountain'),
    () => {
      boardMode = boardMode === 'mountain' ? 'leaderboard' : 'mountain';
      render();
    }
  )}${button(
    boardExpanded ? tx('Exit large view') : tx('Large view'),
    () => {
      boardExpanded = !boardExpanded;
      render();
    },
    true
  )}</div></header>${focused ? ui`<div class="board-spotlight"><span class="board-rank">#${focused.rank}</span><div class="board-spotlight-name"><small>${boardFocus ? 'SELECTED CLIMBER' : tx('LEADING THE CLIMB')}</small><strong>${esc(focused.nick)}</strong></div><div class="board-spotlight-stat"><strong>${boardProgress(focused, total)}<span> / ${total}</span></strong><small>correct answers</small></div><div class="board-spotlight-stat"><strong>${Number(focused.score) || 0}</strong><small>points</small></div>${badge(focused.connected ? 'connected' : 'offline')}</div>` : ''}${boardMode === 'mountain' ? ui`<div class="climb-scene-scroll" data-preserve-scroll="climb-scene"><svg class="climb-scene" viewBox="0 0 1000 400" role="group" aria-label="Mountain from zero to ${total} correct answers. Numbered circles show participant counts at each checkpoint."><defs><linearGradient id="climb-sky" x1="0" y1="0" x2="0" y2="1"><stop stop-color="#edf6fb"/><stop offset="1" stop-color="#f9fbfc"/></linearGradient><linearGradient id="climb-rock" x1="0" y1="0" x2="0" y2="1"><stop stop-color="#bad1df"/><stop offset="1" stop-color="#e4eef2"/></linearGradient></defs><rect width="1000" height="400" rx="16" fill="url(#climb-sky)"/><circle cx="100" cy="64" r="27" fill="#ffe6a2"/><path d="M0 260 150 130 280 260 465 105 650 280 840 145 1000 280V400H0Z" fill="#e5eef3"/><path d="M0 370 240 265 420 290 620 150 744 191 919 52 1000 174V400H0Z" fill="url(#climb-rock)"/><path d="m859 100 60-48 49 74-39-16-20 9-17-24Z" fill="#fff"/><path d="M919 52V12m0 0 38 10-38 10" fill="#edbd27" stroke="#394e67" stroke-width="3" stroke-linejoin="round"/><polyline points="${route}" fill="none" stroke="#a6bac7" stroke-width="15" stroke-linecap="round" opacity=".35"/><polyline points="${route}" fill="none" stroke="#fff" stroke-width="9" stroke-linecap="round"/><polyline points="${route}" fill="none" stroke="#d3a521" stroke-width="3" stroke-dasharray="5 7"/>${ticks}${markers}<text x="970" y="382" text-anchor="end" class="climb-tick">${total} questions · climb at your own pace</text></svg></div><div class="board-legend"><span><i></i> Circle number = students at this checkpoint</span><span>Click a circle to inspect that group</span></div>` : ''}<div class="board-toolbar"><input id="boardSearch" type="search" aria-label="Find a climber" placeholder="Find a student by full name…" value="${esc(boardQuery)}">${button(
    boardTopOnly ? tx('Show everyone') : tx('Top 10'),
    () => {
      boardTopOnly = !boardTopOnly;
      render();
    },
    boardTopOnly
  )}${
    boardCheckpoint !== null
      ? button(
          ui`${checkpointLabel(boardCheckpoint)}/${total} correct · clear filter`,
          () => {
            boardCheckpoint = null;
            render();
          },
          true
        )
      : ''
  }${
    boardQuery
      ? button(tx('Clear search'), () => {
          boardQuery = '';
          render();
        })
      : ''
  }<span class="muted">${filtered.length} of ${all.length}</span></div><div class="climb-leaderboard" data-preserve-scroll="climb-ranking"><div class="climb-table-head"><span>Rank</span><span>Student</span><span>Ascent · correct answers</span><span>Points</span></div>${
    filtered
      .map((s) => {
        const progress = boardProgress(s, total),
          chosen = focused?.nick === s.nick;
        return ui`<div class="climb-student-row ${chosen ? 'is-focused' : ''}" data-climber-name="${esc(s.nick)}"><span class="climb-rank ${s.rank <= 3 ? 'podium' : ''}">${s.rank}</span><button class="climb-student-name" data-action="${boardAction(
          () => {
            boardFocus = s.nick;
            render();
          }
        )}" title="Focus ${esc(s.nick)}"><strong>${esc(s.nick)}</strong><small>${s.connected ? tx('Connected') : tx('Offline · progress saved')}${s.answeredThisRound ? ' · Answer submitted' : ''}</small></button><div class="climb-progress"><div class="climb-track"><span style="width:${(progress / total) * 100}%"></span><i style="left:${(progress / total) * 100}%" aria-hidden="true"></i></div><span class="climb-progress-label"><b>${progress}</b> / ${total} <small>correct</small></span></div><strong class="climb-score">${Number(s.score) || 0}<small>points</small></strong></div>`;
      })
      .join('') || uh('<div class="empty">No climbers match these filters.</div>')
  }</div></section>`;
}
document.addEventListener('input', (event) => {
  if (event.target.id !== 'boardSearch') return;
  const at = event.target.selectionStart;
  boardQuery = event.target.value;
  render();
  const input = $('boardSearch');
  if (input) {
    input.focus({ preventScroll: true });
    if (at !== null) input.setSelectionRange(at, at);
  }
});
document.addEventListener('keydown', (event) => {
  if (event.key === 'Tab' && $('overlay').children.length) {
    const items = [
      ...$('overlay').querySelectorAll('button, input, select, textarea, summary, a[href]'),
    ].filter((el) => !el.disabled && el.getClientRects().length);
    const first = items[0],
      last = items.at(-1);
    if (event.shiftKey && document.activeElement === first) {
      event.preventDefault();
      last?.focus();
    } else if (!event.shiftKey && document.activeElement === last) {
      event.preventDefault();
      first?.focus();
    }
  }
  if (event.key === 'Escape' && $('overlay').children.length) {
    closeModal();
    return;
  }
  if (event.key === 'Escape' && boardExpanded) {
    boardExpanded = false;
    render();
  }
  if (
    (event.key === 'Enter' || event.key === ' ') &&
    event.target.matches('g.climb-marker[data-action]')
  ) {
    event.preventDefault();
    Promise.resolve()
      .then(() => events.get(Number(event.target.dataset.action))?.())
      .catch(fail);
  }
});

// Карточка текущего вопроса. Время считается от серверного deadline с поправкой на разницу
// часов (serverTime), локальный интервал только перерисовывает цифры.
let clockOffset = 0,
  socketLost = false,
  answerRound = null;
const QUESTION_TYPES = {
  choice: 'Multiple choice',
  graph: 'Build graph',
  order: 'Traversal / ordering',
  sort: 'Sorting',
  blank: 'Fill blanks',
};
function liveStatus() {
  if (socketLost) return 'reconnecting';
  if (state.session.status === 'finished') return 'finished';
  if (state.paused) return 'paused';
  if (state.intermission) return 'waiting';
  return 'active';
}
function liveRemaining() {
  const status = liveStatus();
  if (status === 'paused') return Number(state.pauseRemaining) || 0;
  if (status !== 'active' || !state.deadline) return null;
  return Math.max(0, state.deadline - (Date.now() + clockOffset));
}
function clockText(ms) {
  if (ms === null) return '--:--';
  const seconds = Math.ceil(ms / 1000);
  return ui`${String(Math.floor(seconds / 60)).padStart(2, '0')}:${String(seconds % 60).padStart(2, '0')}`;
}
function tickLiveTimer() {
  const el = $('liveTimer');
  if (!el || !state) return;
  const ms = liveRemaining();
  el.textContent = clockText(ms);
  el.classList.toggle('is-low', liveStatus() === 'active' && ms !== null && ms <= 10000);
  const bar = $('liveTimeBar');
  if (bar)
    bar.style.width =
      ms === null || !state.limit ? '0%' : Math.min(100, (ms / state.limit) * 100) + '%';
}
setInterval(tickLiveTimer, 250);
function liveQuestionCard() {
  const status = liveStatus();
  const label = {
    active: tx('Question is open'),
    paused: tx('Paused'),
    waiting: tx('Waiting for the next question'),
    finished: tx('Session finished'),
    reconnecting: tx('Reconnecting…'),
  }[status];
  if (status === 'finished')
    return ui`<section class="card live-question is-finished" aria-label="${esc(tx('Current question'))}"><span class="live-state">${esc(label)}</span><p class="live-note">${esc(tx('Results are saved. Open the saved report to review answers.'))}</p></section>`;
  if (boardExpanded) answerRound = null;
  const roster = state.roster || [],
    offline = roster.filter((s) => !s.connected).length,
    shown = answerRound === state.round,
    ms = liveRemaining(),
    options = Array.isArray(state.currentOptions) ? state.currentOptions : [];
  const hasQuestion = state.round >= 0 && state.currentTitle != null;
  return ui`<section class="card live-question is-${status}" aria-label="${esc(tx('Current question'))}"><div class="live-question-top"><div class="live-question-meta"><span class="live-state">${esc(label)}</span><b>${esc(tx('Question'))} ${state.round + 1} / ${state.roundTotal}</b>${state.currentType ? ui`<span class="tag">${esc(tx(QUESTION_TYPES[state.currentType] || state.currentType))}</span>` : ''}</div><div class="live-timer-box"><strong id="liveTimer" class="live-timer${status === 'active' && ms !== null && ms <= 10000 ? ' is-low' : ''}" role="timer" aria-label="${esc(tx('Time left'))}">${clockText(ms)}</strong><span class="live-time-track" aria-hidden="true"><i id="liveTimeBar" style="width:${ms === null || !state.limit ? 0 : Math.min(100, (ms / state.limit) * 100)}%"></i></span></div></div>${
    hasQuestion
      ? ui`<h2 class="live-title" title="${esc(state.currentTitle)}">${esc(state.currentTitle)}</h2>${state.currentPrompt ? ui`<div class="live-prompt" data-preserve-scroll="live-prompt" tabindex="0">${esc(state.currentPrompt)}${options.length ? ui`<ol class="live-options">${options.map((o) => ui`<li>${esc(o)}</li>`).join('')}</ol>` : ''}</div>` : ''}`
      : ''
  }<div class="live-question-foot"><span class="live-answered"><b>${Number(state.answeredCount) || 0} / ${roster.length}</b> ${esc(tx('answered'))}${offline ? ui` · ${offline} ${esc(tx('offline'))}` : ''}${roster.length ? '' : ui` · ${esc(tx('Nobody has joined yet'))}`}</span>${
    hasQuestion && state.currentAnswer != null
      ? button(shown ? tx('Hide answer') : tx('Show answer'), () => {
          answerRound = shown ? null : state.round;
          render();
        })
      : ''
  }</div>${
    hasQuestion && shown
      ? ui`<div class="answerbox correct live-answer"><small>${esc(tx('CORRECT ANSWER'))} · ${esc(tx('visible only in this control panel'))}</small><p>${esc(state.currentAnswer)}</p></div>`
      : ''
  }</section>`;
}

function lobbyView() {
  if (!state) return heading(tx('Opening session…'), tx('Connecting to your classroom.'));
  const running = state.session.status === 'running',
    finished = state.session.status === 'finished';
  const checks = new Map((state.attendance || []).map((c) => [c.nick, c]));
  const prep =
    state.session.preparation || JSON.parse(localStorage.getItem('ac.prep.' + room) || '{}');
  return (
    heading(
      state.session.metadata?.title || prep.title || tx('Classroom lobby'),
      ui`${state.session.status} · Group ${state.session.stream} · ${state.roster.length} participants`,
      button(tx('Project join screen'), projectJoin)
    ) +
    (running || finished
      ? ui`<div class="row">${
          running
            ? button(state.paused ? tx('Resume') : tx('Pause'), () =>
                send({ type: state.paused ? 'resume' : 'pause' })
              ) +
              button('+15 seconds', () => send({ type: 'addTime', ms: 15000 })) +
              button(tx('Skip question'), () =>
                confirmAction(tx('Skip current question?'), () => send({ type: 'skip' }))
              ) +
              button(tx('Finish session'), () =>
                confirmAction(tx('Finish this session and save results?'), () =>
                  send({ type: 'finish' })
                )
              )
            : button(tx('Open saved report'), async () => {
                await navigate('sessions');
              })
        }<span class="tab-leaves">↗ ${(state.leaderboard || []).reduce((n, s) => n + (Number(s.tabLeaves) || 0), 0)} tab leaves</span></div><div class="space"></div>${liveQuestionCard()}<div class="space"></div>${competitionBoard()}<div class="space"></div>`
      : '') +
    ui`<div class="two"><div class="card"><h2>Participants · ${state.roster.length}</h2><p>${state.roster.filter((x) => x.connected).length} connected · ${state.roster.filter((x) => !x.connected).length} offline. Rejoining preserves answers.</p><div class="roster">${state.roster.map((s) => ui`<div class="roster-item"><b>${esc(s.nick)}</b><br>${badge(s.connected ? 'connected' : 'offline')}<br>${badge(checks.get(s.nick)?.status)}<br><span class="tab-leaves">↗ ${Number(state.leaderboard?.find((r) => r.nick === s.nick)?.tabLeaves) || 0} tab leaves</span><div class="space"></div>${button(tx('Confirm presence'), () => markAttendance(s.nick, 'confirmed'))}${button(tx('Not present'), () => markAttendance(s.nick, 'rejected'))}</div>`).join('')}</div></div><aside class="stack"><div class="card empty"><h2>Student access</h2><div class="qr">${state.qrSvg || ''}</div><p><a href="${esc(state.joinUrl)}" target="_blank" rel="noopener">${esc(state.joinUrl)}</a></p>${button(
      tx('Copy join link'),
      async () => {
        await navigator.clipboard.writeText(state.joinUrl);
        toast(tx('Join link copied.'));
      }
    )}</div><div class="card"><h3>Session settings</h3><p>${esc(prep.title || tx('Session'))}</p>${
      running || finished ? ui`<p>${state.roundTotal} questions</p>` : lobbySelection(prep)
    }${
      !running && !finished && !lobbyReady(prep)
        ? button(tx('Prepare session'), configure, true)
        : !running && !finished
          ? button(
              tx('Start session'),
              () => {
                send({ type: 'setStream', stream: prep.stream || 1 });
                send({
                  type: 'start',
                  taskIds: prep.taskIds,
                  importId: prep.importId,
                  title: prep.title,
                });
              },
              true
            )
          : ''
    }</div></aside></div>`
  );
}
// Чужую комнату администратор видит через свой каталог, поэтому недоступность считаем только владельцу.
function lobbyMissing(prep) {
  if (prep.importId || rooms.find((r) => r.id === room)?.owner_id !== me.id) return 0;
  return composition(prep.taskIds || []).missing;
}
function lobbyReady(prep) {
  return Boolean(prep.importId || prep.taskIds?.length || prep.allBank) && !lobbyMissing(prep);
}
// Что именно запустится по Start: тот же состав, который сохранён на сервере.
function lobbySelection(prep) {
  if (prep.importId && prep.repeatOf)
    return ui`<div class="repeat-lobby">${repeatSummary(prep.repeatOf, prep.importCount)}</div>`;
  if (prep.importId) return ui`<p>${esc(tx('One-session JSON bank'))}</p>`;
  const ids = prep.taskIds || [];
  if (ids.length) {
    const c = composition(ids);
    const missing = lobbyMissing(prep);
    return ui`<p class="composition-total"><b>${esc(fill(missing ? '{n} questions selected for the session' : '{n} questions will be shown to students', ids.length))}</b></p>${compositionList(c)}${
      missing
        ? ui`<p class="error">${esc(fill('{n} selected questions are no longer available to your account and will not be started. Remove them to continue.', missing))}</p>`
        : ''
    }`;
  }
  if (prep.allBank) {
    const c = wholeBank();
    return ui`<p class="composition-total"><b>${esc(fill('All {n} permitted questions', c.count))}</b></p>${compositionList(c)}`;
  }
  return ui`<p class="error">${esc(tx('No questions selected. Prepare the session and choose a set before starting.'))}</p>`;
}
async function markAttendance(nick, status) {
  await api('/rooms/' + room + '/attendance', { nick, status });
  toast(tx('Attendance updated.'));
}
function projectJoin() {
  if (!state) return;
  const w = window.open('', '_blank');
  if (!w) throw new Error(tx('Allow pop-ups to open the presenter screen.'));
  w.document.write(
    ui`<!doctype html><html lang="en"><title>Join AlgoClimb</title><body style="font-family:Arial;text-align:center;padding:30px;background:#eff3fa;color:#13243b"><h1>Join the session</h1><div style="width:360px;margin:30px auto">${state.qrSvg || ''}</div><h2>${esc(state.joinUrl)}</h2><p>${state.roster.length} participants joined when this screen opened</p></body></html>`
  );
  w.document.close();
}
function confirmAction(title, fn) {
  modal(
    title,
    uh('<p>This affects the selected classroom.</p>') +
      button(
        tx('Confirm'),
        async () => {
          await fn();
          closeModal();
        },
        true
      )
  );
}
// Точный повтор запускает снимок проведённого занятия, а не текущую библиотеку.
function repeatSummary(sessionId, count) {
  return ui`<strong>${esc(fill('Exact repeat of session #{n}', sessionId))}</strong><span>${esc(fill('{n} questions from the saved snapshot', count ?? '—'))} · ${esc(tx('not added to any library'))}</span>`;
}
const repeatSources = {
  library: 'Question library',
  upload: 'One-session JSON bank',
  legacy: 'Not recorded (legacy session)',
};
const repeatLibrary = {
  same: ['correct', 'Same as in the library'],
  changed: ['incorrect', 'Changed in the library'],
  missing: ['unanswered', 'Not in your library'],
  one_time: ['unanswered', 'One-session bank only'],
  available: ['unanswered', 'In your library'],
};
const repeatProblems = {
  unsupported: 'Cannot be run from the snapshot',
  checker: 'Graded differently now',
  subject: 'No subject access',
  private: 'No longer shared with you',
};
async function repeatSession(id) {
  const plan = await api('/sessions/' + id + '/repeat');
  const total = plan.questions.length;
  const exact = plan.exact;
  const current = plan.current;
  const rows = plan.questions.map((q, i) => {
    const [tone, label] = repeatLibrary[q.library];
    return tr([
      String(i + 1),
      ui`<b>${esc(q.title || tx('Unknown question'))}</b><br><small>${esc([q.set, q.id].filter(Boolean).join(' · '))}</small>`,
      esc(q.type ? tx(q.type) : '—'),
      q.version ? ui`<code>${esc(q.version)}</code>` : esc(tx('not recorded')),
      ui`<span class="pill ${tone}">${esc(tx(label))}</span>${
        q.library === 'changed' ? ui` <code>${esc(q.currentVersion)}</code>` : ''
      }${q.problem ? ui`<br><span class="pill incorrect">${esc(tx(repeatProblems[q.problem]))}</span>` : ''}`,
    ]);
  });
  const exactCard = exact.available
    ? ui`<p>${esc(tx('Starts the questions, answer keys and generated data exactly as they were shown in this session, even if the library has changed since.'))}</p><p>${esc(tx('A new room and a new session are created. This report stays unchanged, and the new results are saved separately.'))}</p>${
        plan.source === 'upload'
          ? ui`<p>${esc(tx('The one-session bank is taken from the snapshot and is not added to any library.'))}</p>`
          : ''
      }${
        plan.checkerRecorded
          ? ''
          : ui`<p class="muted">${esc(tx('This session predates recorded grading-rule versions: questions and answer keys are exact, and answers are graded by the current rules.'))}</p>`
      }<p class="muted">${esc(tx('Start the prepared room within one hour.'))}</p>${button(
        fill('Repeat exactly · {n} questions', exact.count),
        async () => {
          const r = await api('/sessions/' + id + '/repeat', {});
          closeModal();
          picked = new Set();
          room = r.room;
          state = null;
          pendingImport = r.import_id;
          pendingRepeat = { repeatOf: id, importCount: r.count, title: r.title };
          rooms = await api('/rooms');
          await configure();
        },
        true
      )}`
    : ui`<p class="error" id="repeatExactReason">${esc(tx(exact.message))}</p><p id="repeatExactNext">${esc(tx(exact.next))}</p>`;
  const currentCard = current.available
    ? ui`<p>${esc(fill('{n} of {m} questions are in your library now.', current.count).replace('{m}', total))} ${esc(tx('They start in their current library version, which may differ from this session.'))}</p>${
        current.changed
          ? ui`<p class="error">${esc(fill('{n} questions changed in the library after this session.', current.changed))}</p>`
          : ''
      }${
        current.missing
          ? ui`<p class="error">${esc(fill('{n} questions are not in your library and will be left out.', current.missing))}</p>`
          : ''
      }${button(fill('Use current library versions · {n} questions', current.count), async () => {
        closeModal();
        picked = new Set(current.taskIds);
        room = null;
        pendingImport = null;
        pendingRepeat = null;
        await configure();
      })}`
    : ui`<p id="repeatCurrentReason">${esc(tx('None of these questions is in your library now. Upload the bank again or choose another set in the library.'))}</p>`;
  modal(
    tx('Repeat session'),
    ui`<div class="session-summary" id="repeatSummary"><strong>${esc(plan.session.title)}</strong><span>${esc(tx('Source'))}: ${esc(tx(repeatSources[plan.source] || repeatSources.legacy))}${
      plan.repeatOf ? ui` · ${esc(fill('Exact repeat of session #{n}', plan.repeatOf))}` : ''
    }</span><span>${esc(fill(plan.recorded ? '{n} questions recorded in the session snapshot' : '{n} questions known from the session history', total))}</span></div><h3>Composition and versions</h3><p class="muted">The version is a fingerprint of the question text, answer key and checking fields recorded in this session. Every recorded question is listed, including those that cannot be started now.</p><div id="repeatQuestions">${table(
      ['#', tx('Question'), tx('Type'), tx('Recorded version'), tx('Library now')],
      rows
    )}</div><section class="setup-section" id="repeatExact"><h3>Exact repeat of the saved snapshot</h3>${exactCard}</section><section class="setup-section" id="repeatCurrent"><h3>Current library version</h3>${currentCard}</section>`,
    'repeat-plan'
  );
}
async function openReport(id) {
  const nextReport = await api('/sessions/' + id);
  if (page !== 'analytics') rememberPage();
  report = nextReport;
  reportTab = 'overview';
  // Every report starts from the untouched ranking and the conservative rule.
  gradingView = 'all';
  gradingRule = 'manual';
  answerFilter = 'all';
  page = 'analytics';
  render();
  window.scrollTo(0, 0);
}
function reportStudents() {
  return [
    ...new Set([
      ...report.participants.map((x) => x.nick),
      ...report.results.map((x) => x.nick),
      ...report.answers.map((x) => x.nick),
    ]),
  ];
}
function studentAnswers(nick) {
  return report.answers.filter((a) => a.nick === nick);
}
function tabLeaveCount(nick) {
  return report.events.filter((e) => e.kind === 'tableave' && (!nick || e.nick === nick)).length;
}
function studentStats(nick) {
  const a = studentAnswers(nick);
  const result = report.results.find((r) => r.nick === nick);
  return {
    submitted: a.length,
    correct: a.filter((x) => x.correct).length,
    score: result?.total ?? a.reduce((n, x) => n + (x.points || 0), 0),
    rank: result?.place ?? '—',
  };
}
function setReportTab(t) {
  reportTab = t;
  answerFilter = 'all';
  render();
  window.scrollTo(0, 0);
}
function openStudent(n) {
  selectedStudent = n;
  setReportTab('student');
}
function openQuestion(id) {
  selectedQuestion = id;
  setReportTab('question');
}
function accuracy(correct, count) {
  return count ? Math.round((correct / count) * 100) + '%' : '—';
}
function analyticsView() {
  if (!report)
    return (
      heading(tx('Analytics'), tx('Choose a session to inspect its results.')) +
      ui`<div class="card">${historyTable(history)}</div>`
    );
  return (
    heading(
      report.session.title || tx('Session #') + report.session.id,
      ui`${report.session.date} · ${report.questions.length || report.session.question_count || 0} questions · ${reportStudents().length} participants`,
      button(tx('Export CSV'), exportReport) +
        (me.role === 'admin' ? button(tx('Share report'), shareReport) : '')
    ) +
    tabs(
      [
        ['overview', tx('Overview')],
        ['leaderboard', tx('Leaderboard')],
        ['students', tx('Students')],
        ['questions', tx('Questions')],
        ['connections', tx('Connections')],
      ],
      reportTab === 'student' ? 'students' : reportTab === 'question' ? 'questions' : reportTab,
      setReportTab
    ) +
    (
      {
        overview: reportOverview,
        leaderboard: reportLeaderboard,
        students: reportStudentTable,
        student: reportStudent,
        questions: reportQuestionTable,
        question: reportQuestion,
        connections: reportConnections,
      }[reportTab] || reportOverview
    )()
  );
}
function reportOverview() {
  const correct = report.answers.filter((x) => x.correct).length;
  return ui`<div class="grid">${metric(tx('Participants'), reportStudents().length, tx('Open student answer matrix'), () => setReportTab('students'))}${metric(tx('Accuracy'), accuracy(correct, report.answers.length), tx('Correct / submitted answers'), () => setReportTab('questions'))}${metric(tx('Reconnections'), report.connections ? report.connections.summary.affected : report.events.filter((x) => x.kind === 'reconnected').length, tx('Open connection events'), () => setReportTab('connections'))}</div><div class="space"></div><div class="two"><div class="card"><h2>Accuracy by question</h2><p class="muted">Correct / submitted answers · select a bar to inspect the question</p><div class="accuracy-chart"><div class="metric accuracy-bars" style="min-width:${Math.max(240, report.questions.length * 48)}px">${report.questions
    .map((q, i) => {
      const a = report.answers.filter((x) => x.task_id === q.id);
      const correct = a.filter((x) => x.correct).length;
      const label = a.length ? accuracy(correct, a.length) : '—';
      const description = ui`Q${i + 1} · ${q.title} · ${a.length ? label + ' · ' + correct + '/' + a.length + ' correct' : tx('No submissions')}`;
      return ui`<button data-action="${registerAction(() => openQuestion(q.id))}" aria-label="${esc(description)}" title="${esc(description)}" style="height:${a.length ? Math.max(3, (correct / a.length) * 100) : 3}%"><span class="accuracy-value" aria-hidden="true">${label}</span><small>Q${i + 1}</small></button>`;
    })
    .join(
      ''
    )}</div></div><div class="space"></div>${!report.questions.length ? uh('<p>Legacy session: question snapshots were not recorded.</p>') : button(tx('Inspect questions'), () => setReportTab('questions'))}</div><div class="card"><h2>Leaderboard</h2>${report.results
    .slice(0, 3)
    .map(
      (r) =>
        ui`<p>${r.place}. ${button(r.nick, () => openStudent(r.nick))}<br>${r.total} points</p>`
    )
    .join('')}${button(tx('Full leaderboard'), () => setReportTab('leaderboard'))}</div></div>`;
}
function registerAction(fn) {
  const id = ++eventId;
  events.set(id, fn);
  return id;
}
// Attendance eligibility for grading. Location is evidence for review, not proof of identity:
// the default rule admits manual confirmations only, and a missing check never admits anyone.
const GRADING_RULES = {
  manual: { label: 'Manual confirmation only', statuses: ['confirmed'], file: 'grading-manual' },
  manual_or_zone: {
    label: 'Manual confirmation or confident in-zone',
    statuses: ['confirmed', 'in_zone'],
    file: 'grading-manual-or-zone',
  },
};
function gradingBoard(rule = gradingRule) {
  const allowed = (GRADING_RULES[rule] || GRADING_RULES.manual).statuses;
  const checks = new Map((report.checks || []).map((x) => [x.nick, x.status]));
  let next = 0;
  // report.results keeps the saved ranking order, so equal scores keep their original tie order.
  const rows = (report.results || []).map((r) => {
    const status = checks.get(r.nick) || 'not_checked';
    const eligible = allowed.includes(status);
    return {
      nick: r.nick,
      place: r.place,
      total: r.total,
      status,
      eligible,
      gradingRank: eligible ? ++next : null,
      // Anything not admitted and not manually marked absent still needs a teacher decision.
      pending: !eligible && status !== 'rejected',
    };
  });
  return {
    rows,
    eligible: rows.filter((r) => r.eligible),
    pending: rows.filter((r) => r.pending),
    rejected: rows.filter((r) => r.status === 'rejected'),
    zoneUsed: rows.some((r) => r.status === 'in_zone'),
  };
}
function segmented(label, items, current, setter) {
  return ui`<div class="segmented" role="group" aria-label="${esc(label)}"><span class="segmented-label">${esc(label)}</span>${items.map(([v, n]) => ui`<button data-action="${registerAction(() => setter(v))}" class="${current === v ? 'primary' : ''}" aria-pressed="${current === v}">${esc(n)}</button>`).join('')}</div>`;
}
function gradingRuleChoice() {
  return segmented(
    tx('Eligibility rule'),
    Object.entries(GRADING_RULES).map(([v, r]) => [v, tx(r.label)]),
    gradingRule,
    (v) => {
      gradingRule = v;
      render();
    }
  );
}
function gradingSummary(board) {
  return ui`<p class="grading-summary" role="status"><b>${board.eligible.length}</b> / <b>${board.rows.length}</b> eligible for grading · <b>${board.pending.length}</b> awaiting review · <b>${board.rejected.length}</b> marked not present</p>${gradingRule === 'manual_or_zone' && !board.zoneUsed ? uh('<p class="muted grading-note">No confident in-zone location results in this session: only manual confirmations count.</p>') : ''}`;
}
async function reviewAttendance(nick, status) {
  const id = report.session.id;
  await api('/sessions/' + id + '/attendance', { nick, status });
  const fresh = await api('/sessions/' + id);
  if (report?.session.id !== id) return;
  report = fresh;
  render();
  toast(tx('Attendance updated.'));
}
function reviewActions(row) {
  if (!report.canReview) return '';
  return (
    (row.status === 'confirmed'
      ? ''
      : button(tx('Confirm presence'), () => reviewAttendance(row.nick, 'confirmed'))) +
    (row.status === 'rejected'
      ? ''
      : button(tx('Not present'), () => reviewAttendance(row.nick, 'rejected')))
  );
}
function reportLeaderboard() {
  const board = gradingBoard();
  const eligibleOnly = gradingView === 'eligible';
  const controls =
    segmented(
      tx('Ranking'),
      [
        ['all', tx('All participants')],
        ['eligible', tx('Eligible for grading')],
      ],
      gradingView,
      (v) => {
        gradingView = v;
        render();
      }
    ) + gradingRuleChoice();
  const answers = (r) => button(tx('View all answers'), () => openStudent(r.nick));
  const body = eligibleOnly
    ? table(
        [
          tx('Grading rank'),
          tx('Overall rank'),
          tx('Student'),
          tx('Score'),
          tx('Correct'),
          tx('Tab leaves'),
          tx('Attendance'),
          '',
        ],
        board.eligible.map((r) =>
          tr([
            ui`<b class="grading-rank">${r.gradingRank}</b>`,
            r.place,
            esc(r.nick),
            r.total,
            studentStats(r.nick).correct,
            tabLeaveCount(r.nick),
            badge(r.status),
            answers(r) + reviewActions(r),
          ])
        )
      ) +
      (board.rows.length > board.eligible.length
        ? ui`<div class="space"></div><h3>Not eligible under this rule</h3><p class="muted">These participants keep their quiz result and overall rank. Review them before awarding grades.</p>` +
          table(
            [tx('Overall rank'), tx('Student'), tx('Score'), tx('Attendance'), ''],
            board.rows
              .filter((r) => !r.eligible)
              .map((r) =>
                tr([r.place, esc(r.nick), r.total, badge(r.status), answers(r) + reviewActions(r)])
              )
          )
        : '')
    : table(
        [
          tx('Rank'),
          tx('Student'),
          tx('Score'),
          tx('Correct'),
          tx('Tab leaves'),
          tx('Attendance'),
          tx('Grading rank'),
          '',
        ],
        board.rows.map((r) =>
          tr([
            r.place,
            esc(r.nick),
            r.total,
            studentStats(r.nick).correct,
            tabLeaveCount(r.nick),
            badge(r.status),
            r.gradingRank ?? '—',
            answers(r) + reviewActions(r),
          ])
        )
      );
  return ui`<div class="card"><h2>Leaderboard</h2><p>Quiz results are preserved separately from attendance. Review the top 10 before awarding grades.</p><div class="grading-controls">${controls}</div>${gradingSummary(board)}${body}</div>`;
}
function answerStatus(a) {
  return !a ? 'unanswered' : a.correct ? 'correct' : 'incorrect';
}
function reportStudentTable() {
  const names = reportStudents().filter((n) =>
    n.toLowerCase().includes(studentFilter.toLowerCase())
  );
  return ui`<div class="toolbar"><input id="studentSearch" placeholder="Search student name" value="${esc(studentFilter)}">${button(
    tx('Search'),
    () => {
      studentFilter = $('studentSearch').value;
      render();
    }
  )}</div><div class="card"><h2>Student × question results</h2><p>Click a name for the full answer report. Scroll horizontally for all questions.</p>${table(
    [
      tx('Student'),
      tx('Score'),
      tx('Submitted'),
      tx('Correct'),
      tx('Tab leaves'),
      ...report.questions.map((q, i) => 'Q' + (i + 1)),
    ],
    names.map((n) => {
      const s = studentStats(n);
      return tr([
        button(n, () => openStudent(n)),
        s.score,
        s.submitted,
        s.correct,
        tabLeaveCount(n),
        ...report.questions.map((q) => {
          const a = report.answers.find((x) => x.nick === n && x.task_id === q.id);
          return button(a ? (a.correct ? '✓' : '✕') : '—', () => {
            selectedStudent = n;
            selectedQuestion = q.id;
            setReportTab('student');
            document.getElementById('answer-' + q.id)?.scrollIntoView({ block: 'center' });
          });
        }),
      ]);
    })
  )}</div>`;
}
function answerFilters() {
  return ui`<div class="toolbar">${[
    ['all', tx('All answers')],
    ['incorrect', tx('Incorrect')],
    ['unanswered', tx('No answer')],
    ['correct', tx('Correct')],
  ]
    .map(([v, n]) =>
      button(
        n,
        () => {
          answerFilter = v;
          render();
        },
        answerFilter === v
      )
    )
    .join('')}</div>`;
}
function reportStudent() {
  const s = studentStats(selectedStudent);
  return ui`<p>${button(tx('← All students'), () => setReportTab('students'))}</p>${heading(selectedStudent, tx('Full answers for this session'))}<div class="grid">${metric(tx('Score'), s.score, tx('Rank ') + s.rank)}${metric(tx('Correct'), s.correct, accuracy(s.correct, s.submitted))}${metric(tx('Submitted'), s.submitted, 'of ' + report.questions.length)}${metric(tx('Tab leaves'), tabLeaveCount(selectedStudent), tx('Recorded while a question was visible'))}</div><div class="space"></div>${answerFilters()}<div class="stack">${
    report.questions
      .filter(
        (q) =>
          answerFilter === 'all' ||
          answerStatus(
            report.answers.find((a) => a.nick === selectedStudent && a.task_id === q.id)
          ) === answerFilter
      )
      .map((q, i) => {
        const a = report.answers.find((x) => x.nick === selectedStudent && x.task_id === q.id);
        return ui`<article class="card" id="answer-${esc(q.id)}"><div class="heading"><h2>Q${report.questions.indexOf(q) + 1} · ${esc(q.title)}</h2>${badge(answerStatus(a))}</div><p>${esc(q.prompt)}</p><div class="answers"><div class="answerbox ${answerStatus(a)}"><small>STUDENT ANSWER</small><p>${esc(a ? (a.answer_text ?? tx('Detailed answer not recorded in this legacy session.')) : tx('No answer submitted'))}</p></div><div class="answerbox correct"><small>CORRECT ANSWER</small><p>${esc(q.correctAnswer)}</p></div></div><p>${a ? (a.duration_ms / 1000).toFixed(1) + ' seconds · ' + (a.points ?? '—') + ' points' : tx('No submission')}</p>${button(tx('Question statistics'), () => openQuestion(q.id))}</article>`;
      })
      .join('') ||
    uh(
      '<div class="card">No matching answer details. Legacy sessions may not have question snapshots.</div>'
    )
  }</div>`;
}
function reportQuestionTable() {
  return ui`<div class="card"><h2>Question performance</h2>${table(
    [tx('Question'), tx('Type'), tx('Submitted'), tx('Correct'), tx('Accuracy'), ''],
    report.questions.map((q, i) => {
      const a = report.answers.filter((x) => x.task_id === q.id),
        c = a.filter((x) => x.correct).length;
      return tr([
        ui`Q${i + 1} · ${esc(q.title)}${q.version ? ` · v${q.version}` : ''}`,
        esc(q.type),
        a.length,
        c,
        accuracy(c, a.length),
        button(tx('Inspect answers'), () => openQuestion(q.id)),
      ]);
    })
  )}${!report.questions.length ? uh('<p>Detailed snapshots are unavailable for legacy sessions. Existing results remain preserved.</p>') : ''}</div>`;
}
function reportQuestion() {
  const q = report.questions.find((x) => x.id === selectedQuestion);
  if (!q) return reportQuestionTable();
  const names = reportStudents().filter(
    (n) =>
      answerFilter === 'all' ||
      answerStatus(report.answers.find((a) => a.nick === n && a.task_id === q.id)) === answerFilter
  );
  const a = report.answers.filter((x) => x.task_id === q.id);
  return ui`<p>${button(tx('← All questions'), () => setReportTab('questions'))}</p>${heading(q.title, q.type)}<div class="two"><div class="card"><p>${esc(q.prompt)}</p><div class="answerbox correct"><small>CORRECT ANSWER</small><p>${esc(q.correctAnswer)}</p></div></div><div class="card"><h2>Response distribution</h2><p>${a.filter((x) => x.correct).length} correct</p><p>${a.filter((x) => !x.correct).length} incorrect</p><p>${reportStudents().length - a.length} unanswered</p><b>${accuracy(a.filter((x) => x.correct).length, a.length)} accuracy</b></div></div><div class="space"></div><div class="card"><h2>Every participant's answer</h2>${answerFilters()}${table(
    [tx('Student'), tx('Student answer'), tx('Correct answer'), tx('Result'), ''],
    names.map((n) => {
      const answer = report.answers.find((x) => x.nick === n && x.task_id === q.id);
      return tr([
        esc(n),
        esc(answer ? (answer.answer_text ?? tx('Not recorded')) : tx('No answer')),
        esc(q.correctAnswer),
        badge(answerStatus(answer)),
        button(tx('Student report'), () => openStudent(n)),
      ]);
    })
  )}</div>`;
}
function fmtSeconds(ms) {
  return ms === null || ms === undefined ? '—' : (ms / 1000).toFixed(ms < 10000 ? 1 : 0) + ' s';
}
function connectionSummary(c) {
  const s = c.summary;
  if (!s.affected) return tx('No connection losses were recorded for participants in this session.');
  const parts = [`${s.affected} ${tx('participant(s) lost the connection')}`];
  if (s.returned.length) {
    const range =
      s.minRecoveryMs === s.maxRecoveryMs
        ? fmtSeconds(s.maxRecoveryMs)
        : fmtSeconds(s.minRecoveryMs) + '–' + fmtSeconds(s.maxRecoveryMs);
    parts.push(`${s.returned.length} ${tx('returned')} (${range})`);
  }
  if (s.notReturned.length) parts.push(`${s.notReturned.length} ${tx('did not return')}`);
  const unknown = s.unknownCause
    ? '; ' + tx('the cause of some disconnects is unknown')
    : '';
  return parts.join(', ') + unknown + '.';
}
function nickList(list) {
  return list.length ? list.map(esc).join(', ') : '—';
}
function reportConnectionHealth() {
  const c = report.connections;
  if (!c)
    return ui`<div class="card"><h2>${tx('Connection diagnostics')}</h2><p class="muted">${tx('This session was saved before connection diagnostics were available.')}</p></div>`;
  const s = c.summary;
  const stats = c.stats || [];
  const avg = (sum, n) => (n ? Math.round(sum / n) : null);
  const hbN = stats.reduce((a, x) => a + (x.hbN || 0), 0);
  const ackN = stats.reduce((a, x) => a + (x.ackN || 0), 0);
  const versions = [...new Set(stats.map((x) => x.appVersion).filter(Boolean))];
  const redelivered = stats.reduce((a, x) => a + (x.redelivered || 0), 0);
  const cause = (i) =>
    i.cause
      ? esc(i.cause === 'closed' && i.closeCode ? tx('Closed, code ') + i.closeCode : i.cause.replaceAll('_', ' '))
      : tx('Cause unknown');
  return ui`<div class="card"><h2>${tx('Connection diagnostics')}</h2><p><strong>${esc(connectionSummary(c))}</strong></p><p class="muted">${tx('A disconnect is an observation. Without a recorded close reason the cause stays unknown; it is not guessed.')}</p><div class="grid">${metric(tx('Returned'), s.returned.length, nickList(s.returned))}${metric(tx('Did not return'), s.notReturned.length, nickList(s.notReturned))}${metric(tx('No answers'), s.noAnswers.length, tx('Stayed connected: ') + nickList(s.noAnswersStayedConnected))}</div><p class="muted">${tx('No answers is shown separately: silence is not a network failure.')}</p><p class="muted">${tx('Heartbeat round trip, mean / worst: ')}${hbN ? esc(avg(stats.reduce((a, x) => a + (x.hbSum || 0), 0), hbN) + ' / ' + Math.max(...stats.map((x) => x.hbMax || 0)) + ' ms') : '—'} · ${tx('Answer acknowledgement, mean / worst: ')}${ackN ? esc(avg(stats.reduce((a, x) => a + (x.ackSum || 0), 0), ackN) + ' / ' + Math.max(...stats.map((x) => x.ackMax || 0)) + ' ms') : '—'} · ${tx('Answers re-sent after reconnecting: ')}${redelivered} · ${tx('App version: ')}${esc(versions.join(', ') || '—')}</p>${table(
    [tx('Started'), tx('Student'), tx('Recovery'), tx('Observed cause'), tx('Attempts'), tx('Outcome')],
    c.intervals.map((i) =>
      tr([
        esc(i.startedAt),
        esc(i.nick),
        esc(i.endedAt ? fmtSeconds(i.recoveryMs) : '—'),
        cause(i),
        esc(i.attempts + (i.flaps ? ' (+' + i.flaps + ' ' + tx('brief drops') + ')' : '')),
        esc(i.endedAt ? tx('Returned') : tx('Did not return')),
      ])
    )
  )}</div><div class="space"></div>`;
}
function reportConnections() {
  return ui`${reportConnectionHealth()}<div class="card"><h2>Connection & classroom events</h2><p><strong>${tabLeaveCount()} tab leaves recorded</strong></p><p>Tab leaves are recorded when a student hides the page while a question is displayed and connected. They do not prove cheating. Offline exits, lobby and finished screens are not counted.</p><p>A disconnect event records an observation; it does not establish the cause. Older sessions may not contain connection events.</p>${table(
    [tx('Time'), tx('Student'), tx('Event'), ''],
    report.events.map((e) =>
      tr([
        esc(e.at),
        esc(e.nick),
        badge(e.kind === 'tableave' ? tx('Tab left') : e.kind),
        button(tx('Student report'), () => openStudent(e.nick)),
      ])
    )
  )}</div>`;
}
function shareReport() {
  modal(
    tx('Read-only report access'),
    ui`${input('shareEmail', tx('Teacher email'))}<label>Subject sections in this report</label>${sectionChecks(report.session.sections || [])}<p>For a legacy report, select the sections after checking its question sets. The teacher must already have subject access, or an unused invitation. Session ownership and room controls stay unchanged.</p>${formError()}${button(
      tx('Grant view access'),
      () =>
        formTask(async () => {
          await api('/admin/sessions/' + report.session.id + '/access', {
            email: $('shareEmail').value,
            sections: readSections(),
          });
          closeModal();
          toast(tx('Read-only report access granted.'));
        }),
      true
    )}${button(tx('Revoke view access'), () =>
      formTask(async () => {
        await api('/admin/sessions/' + report.session.id + '/access', {
          email: $('shareEmail').value,
          action: 'revoke',
        });
        closeModal();
        toast(tx('Report access revoked.'));
      })
    )}`
  );
}
function reportFilename(rule = '') {
  const clean = (value) =>
    String(value ?? '')
      .normalize('NFKC')
      .replace(/[\\/:*?"<>|\u0000-\u001f\u007f]/g, '-')
      .replace(/\s+/g, ' ')
      .replace(/^[.\s-]+|[.\s-]+$/g, '')
      .slice(0, 100);
  const title = clean(report.session.title) || 'session';
  const group = clean(report.session.stream);
  return (
    [
      'algoclimb',
      title,
      group ? 'group-' + group : '',
      clean(report.session.date),
      clean(report.session.id),
      GRADING_RULES[rule]?.file || 'all',
    ]
      .filter(Boolean)
      .join('_') + '.csv'
  );
}
function exportReport() {
  // Same rule and the same derived list as the Leaderboard tab shows.
  const rule = gradingRule;
  const board = gradingBoard(rule);
  const eligibleFirst = gradingView === 'eligible';
  modal(
    tx('Export results'),
    ui`<p>Keep quiz results separate from attendance. Spreadsheet cells are escaped to prevent formula execution.</p><p>Eligibility rule: <b>${esc(tx(GRADING_RULES[rule].label))}</b></p>${gradingSummary(board)}${
      board.pending.length
        ? ui`<div class="grading-pending"><h3>Review before exporting</h3><p class="muted">These participants are not in the grading list under the selected rule.</p><ul>${board.pending.map((r) => ui`<li><span>#${r.place} ${esc(r.nick)}</span> ${badge(r.status)}</li>`).join('')}</ul>${button(
            tx('Review attendance'),
            () => {
              closeModal();
              gradingView = 'eligible';
              setReportTab('leaderboard');
            }
          )}</div>`
        : ''
    }<div class="row">${button(tx('All participants · CSV'), () => downloadCsv(false), !eligibleFirst)}${button(tx('Eligible for grading · CSV'), () => downloadCsv(true), eligibleFirst)}</div>`
  );
  function downloadCsv(eligibleOnly) {
    const csv = (
      eligibleOnly
        ? [
            [
              tx('Grading rank'),
              tx('Overall rank'),
              tx('Student'),
              tx('Score'),
              tx('Attendance'),
              tx('Eligibility rule'),
            ],
            ...board.eligible.map((r) => [
              r.gradingRank,
              r.place,
              r.nick,
              r.total,
              r.status,
              tx(GRADING_RULES[rule].label),
            ]),
          ]
        : [
            [tx('Rank'), tx('Student'), tx('Score'), tx('Attendance')],
            ...board.rows.map((r) => [r.place, r.nick, r.total, r.status]),
          ]
    )
      .map((row) =>
        row
          .map(
            (v) =>
              '"' + String(/^[=+\-@\t\r]/.test(String(v)) ? "'" + v : v).replaceAll('"', '""') + '"'
          )
          .join(',')
      )
      .join('\r\n');
    const url = URL.createObjectURL(new Blob(['﻿' + csv], { type: 'text/csv;charset=utf-8' }));
    const a = document.createElement('a');
    a.href = url;
    a.download = reportFilename(eligibleOnly ? rule : '');
    a.click();
    URL.revokeObjectURL(url);
  }
}
function keysView() {
  return (
    heading(
      tx('API keys'),
      tx('Read only your sessions and results · expires after 24 hours'),
      button(
        tx('Create API key'),
        () => {
          modal(
            tx('Create API key'),
            ui`${input('keyName', tx('Key name'), tx('Research export'))}${formError()}${button(
              tx('Generate'),
              () =>
                formTask(async () => {
                  const r = await api('/keys', { name: $('keyName').value });
                  modal(
                    tx('Copy your key — shown once'),
                    ui`<pre>${esc(r.token)}</pre><p>Expires ${new Date(r.expires_at * 1000).toLocaleString()}</p><code>Authorization: Bearer &lt;key&gt;</code>`
                  );
                  keys = await api('/keys');
                  render();
                }),
              true
            )}`
          );
        },
        true
      )
    ) +
    ui`<div class="card">${table(
      [tx('Name'), tx('Expires'), tx('Status'), ''],
      keys.map((k) =>
        tr([
          esc(k.name),
          new Date(k.expires_at * 1000).toLocaleString(),
          k.revoked
            ? tx('Revoked')
            : k.expires_at * 1000 < Date.now()
              ? tx('Expired')
              : tx('Active'),
          button(tx('Revoke'), async () => {
            await api('/keys/' + k.id + '/revoke', {});
            await navigate('keys');
          }),
        ])
      )
    )}</div><div class="space"></div><div class="card"><h2>Read-only endpoints</h2><pre>GET /api/v1/sessions\nGET /api/v1/sessions/{id}\nGET /api/v1/sessions/{id}/results\nGET /api/v1/sessions/{id}/answers\nGET /api/v1/sessions/{id}/events</pre><p>Ownership and current subject permissions apply on every request.</p></div>`
  );
}
function requestsView() {
  return (
    heading(
      tx('Feedback & requests'),
      tx('Access to subjects, new subject proposals, shared publication and feedback.'),
      button(tx('New request'), newRequest, true)
    ) + ui`<div class="card">${requestTable()}</div>`
  );
}
function requestTable() {
  return table(
    [tx('Type'), tx('Request target'), tx('Message'), tx('Status'), tx('Reply'), ''],
    requests.map((r) =>
      tr([
        esc(r.kind),
        esc(r.target_label || r.title),
        esc(r.message),
        badge(r.status),
        esc(r.reply),
        me.role === 'admin' ? button(tx('Review'), () => resolveRequest(r)) : '',
      ])
    )
  );
}
async function newRequest() {
  const options = await api('/requests/options');
  const subjects = Object.entries(options.sections);
  const sets = options.sets.map(({ id, section, title }) => [
    id,
    `${options.sections[section]} · ${title}`,
  ]);
  const targets = {
    feedback: 'requestTitle',
    subject_access: 'requestSection',
    new_subject: 'requestSubjectName',
    publish: 'requestSet',
  };
  modal(
    tx('Send a request'),
    ui`${field(
      'requestKind',
      tx('Request type'),
      [
        ['feedback', tx('Feedback / report a problem')],
        ['subject_access', tx('Access to existing subject')],
        ['new_subject', tx('Propose new subject')],
        ['publish', tx('Publish my set for everyone')],
      ],
      'feedback'
    )}<div data-request-target="feedback">${input('requestTitle', tx('Problem title'))}</div>
    <div data-request-target="subject_access" hidden>${field('requestSection', tx('Existing subject'), [['', tx('Choose a subject')], ...subjects], '')}</div>
    <div data-request-target="new_subject" hidden>${input('requestSubjectName', tx('New subject name'))}</div>
    <div data-request-target="publish" hidden>${sets.length ? field('requestSet', tx('Personal set'), [['', tx('Choose a personal set')], ...sets], '') : ui`<p class="muted">${esc(tx('You have no personal sets in subjects you can access.'))}</p>`}</div>
    <label for="requestMessage">Message</label><textarea id="requestMessage" class="full" rows="4" required></textarea>${formError()}<div id="requestActions">${button(
      tx('Send'),
      () =>
        formTask(async () => {
          const kind = $('requestKind').value;
          const target = $(targets[kind]);
          const message = $('requestMessage');
          if (!target?.reportValidity() || !message.reportValidity()) return;
          const key = { subject_access: 'section_id', publish: 'set_id' }[kind] || 'title';
          await api('/requests', { kind, [key]: target.value, message: message.value });
          closeModal();
          await navigate('requests');
        }),
      true
    )}</div>`
  );
  for (const id of ['requestSection', 'requestSet']) {
    const select = $(id);
    if (select) select.required = true;
  }
  $('requestKind').addEventListener('change', ({ target }) => {
    $('overlay')
      .querySelectorAll('[data-request-target]')
      .forEach((group) => {
        group.hidden = group.dataset.requestTarget !== target.value;
      });
    $('requestActions').querySelector('button').disabled =
      target.value === 'publish' && !sets.length;
    $('formError').hidden = true;
  });
}
function adminView() {
  if (!adminData) return '';
  return (
    heading(
      tx('Administration'),
      tx('Owner controls · Invitations are delivered manually, without SMTP.'),
      button(tx('Invite teacher'), invite, true)
    ) +
    ui`<div class="card"><h2>Teachers</h2>${table(
      [tx('Name'), tx('Email login'), tx('Subjects'), tx('Access'), ''],
      adminData.users.map((u) =>
        tr([
          esc(u.name),
          esc(u.email),
          esc(u.sections.join(', ')),
          u.active
            ? u.suspend_after
              ? tx('Until current class ends')
              : tx('Active')
            : tx('Suspended'),
          u.role !== 'admin' ? button(tx('Manage'), () => manage(u)) : tx('Owner'),
        ])
      )
    )}</div><div class="space"></div><div class="card"><h2>Invitations & recovery links</h2>${table(
      [tx('Email'), tx('Kind'), tx('Expires'), tx('Status'), ''],
      adminData.invitations.map((i) =>
        tr([
          esc(i.email),
          esc(i.kind),
          new Date(i.expires * 1000).toLocaleString(),
          i.used
            ? tx('Used / cancelled')
            : i.expires * 1000 < Date.now()
              ? tx('Expired')
              : tx('Available'),
          button(tx('Cancel'), async () => {
            await api('/admin/invitations/' + i.id + '/cancel', {});
            await navigate('admin');
          }),
        ])
      )
    )}</div><div class="space"></div><div class="card"><h2>Requests</h2>${requestTable()}</div><div class="space"></div><div class="card"><h2>Saved personal / shared sets</h2>${table(
      [tx('Set'), 'ID', tx('Subject'), tx('Visibility')],
      adminData.sets.map((s) => tr([esc(s.title), esc(s.id), esc(s.section), badge(s.visibility)]))
    )}</div><div class="space"></div><div class="card"><h2>API keys</h2>${table(
      [tx('Name'), tx('Owner'), tx('Status'), ''],
      adminData.keys.map((k) =>
        tr([
          esc(k.name),
          esc(k.owner_id || tx('Legacy')),
          k.revoked ? tx('Revoked') : new Date(k.expires_at * 1000).toLocaleString(),
          button(tx('Revoke'), async () => {
            await api('/keys/' + k.id + '/revoke', {});
            await navigate('admin');
          }),
        ])
      )
    )}</div><div class="space"></div><div class="card"><h2>Audit log</h2>${table(
      [tx('When'), tx('Action'), tx('Target')],
      adminData.audit.map((a) =>
        tr([new Date(a.at * 1000).toLocaleString(), esc(a.action), esc(a.target)])
      )
    )}</div>`
  );
}
function sectionChecks(selected = []) {
  return Object.entries(catalog.sections)
    .map(
      ([id, n]) =>
        ui`<label class="checkrow"><input type="checkbox" data-section="${esc(id)}" ${selected.includes(id) ? 'checked' : ''}>${esc(n)}</label>`
    )
    .join('');
}
function readSections() {
  return [...document.querySelectorAll('[data-section]:checked')].map((x) => x.dataset.section);
}
function invite() {
  modal(
    tx('Invite a teacher'),
    ui`${input('inviteEmail', tx('Email login'))}<label>Allowed subjects</label>${sectionChecks()}<p>Single-use link · 48 hours. Send it privately. Email is a login, not verified by a mail service.</p>${formError()}${button(
      tx('Create invitation'),
      () =>
        formTask(async () => {
          const r = await api('/admin/invite', {
            email: $('inviteEmail').value,
            sections: readSections(),
          });
          showInvitation(r);
        }),
      true
    )}`
  );
}
function showInvitation(r) {
  const link = location.origin + '/workspace#' + r.kind + '=' + r.token;
  modal(
    r.kind === 'recover' ? tx('Password recovery link') : tx('Invitation ready'),
    ui`<p>Send this link privately to the intended teacher. It can be used once.</p><textarea readonly class="full" rows="4">${esc(link)}</textarea><p>Expires in ${Math.round(r.expires_in / 3600)} hours. No email is sent automatically.</p>`
  );
}
function manage(u) {
  modal(
    tx('Manage ') + u.name,
    ui`<label>Allowed subjects</label>${sectionChecks(u.sections)}${formError()}${button(
      tx('Save permissions'),
      () =>
        formTask(async () => {
          await api('/admin/users/' + u.id, { sections: readSections() });
          closeModal();
          await navigate('admin');
        }),
      true
    )}<div class="space"></div>${button(tx('Issue password recovery link'), async () => showInvitation(await api('/admin/invite', { kind: 'recover', user_id: u.id })))}${button(
      tx('Revoke logins & API keys'),
      () =>
        confirmAction(tx('Revoke all access credentials?'), async () => {
          await api('/admin/users/' + u.id, { action: 'revoke' });
          await navigate('admin');
        })
    )}<div class="space"></div>${button(tx('Suspend after current class'), () =>
      confirmAction(tx('Suspend when the current class finishes?'), async () => {
        await api('/admin/users/' + u.id, { action: 'suspend', after_session: true });
        await navigate('admin');
      })
    )}${button(u.active ? tx('Suspend & stop now') : tx('Restore access'), () =>
      confirmAction(tx('Change teacher access?'), async () => {
        await api('/admin/users/' + u.id, { action: u.active ? 'suspend' : 'activate' });
        await navigate('admin');
      })
    )}<div class="space"></div>${button(tx('Remove account & transfer sets to owner'), () =>
      confirmAction(
        tx(
          'Remove access, stop live classes and transfer personal sets? Historical attribution is preserved.'
        ),
        async () => {
          await api('/admin/users/' + u.id, { action: 'delete' });
          await navigate('admin');
        }
      )
    )}`
  );
}
function resolveRequest(r) {
  modal(
    tx('Review request'),
    ui`<p>${esc(r.kind)} · ${esc(r.target_label || r.title)}</p><p>${esc(r.message)}</p>${field(
      'requestStatus',
      tx('Decision'),
      [
        ['approved', tx('Approve')],
        ['declined', tx('Decline')],
        ['needs_information', tx('Ask for information')],
        ['resolved', tx('Resolved')],
      ],
      'approved'
    )}${input('requestReply', tx('Reply'), '')}${formError()}${button(
      tx('Save decision'),
      () =>
        formTask(async () => {
          await api('/admin/requests/' + r.id, {
            status: $('requestStatus').value,
            reply: $('requestReply').value,
          });
          closeModal();
          await navigate('admin');
        }),
      true
    )}`
  );
}
async function authView() {
  const status = await api('/status');
  const fragment = new URLSearchParams(location.hash.slice(1));
  const token = fragment.get('invite') || fragment.get('recover');
  const recovering = fragment.has('recover');
  if (token) window.history.replaceState(null, '', location.pathname);
  const setup = !status.initialized;
  $('app').innerHTML =
    ui`<div class="auth card"><div class="brand">Algo<em>Climb</em></div>${languageButton()}<h1>${token ? (recovering ? tx('Reset password') : tx('Accept invitation')) : setup ? tx('Create owner account') : tx('Teacher sign in')}</h1><p>${token ? tx('This link works once. No email delivery is required.') : setup ? tx('Use the existing teacher key once to create the owner account.') : tx('Use your personal account. Request an invitation or recovery link from the administrator.')}</p><form id="authForm">${setup && !token ? input('bootstrapKey', tx('Existing teacher key'), '', 'password') : ''}${!token || setup ? input('authEmail', setup ? tx('Email login') : tx('Username or email'), '', setup ? 'email' : 'text') : ''}${setup || (token && !recovering) ? input('authName', tx('Full name')) + input('authSubject', tx('Teaching subject / institution')) : ''}${input('authPassword', tx('Password · 10–256 characters'), '', 'password')}${formError()}<button class="primary full" type="submit">${token ? tx('Activate / reset account') : setup ? tx('Create owner account') : tx('Sign in')}</button></form><p class="footnote">Use your assigned username or email login. No SMTP is configured; invitations and recovery links are issued by the administrator.</p></div>`;
  $('authForm').onsubmit = (e) => {
    e.preventDefault();
    formTask(async () => {
      const body = { password: $('authPassword').value };
      if ($('authEmail')) body.email = $('authEmail').value;
      if ($('authName')) {
        body.name = $('authName').value;
        body.subject = $('authSubject').value;
      }
      if (token) body.token = token;
      if ($('bootstrapKey')) body.key = $('bootstrapKey').value;
      me = await api(token ? '/activate' : setup ? '/setup' : '/login', body);
      await refreshCatalog();
      await navigate('home');
    });
  };
}
(async () => {
  await window.ACI18n?.ready;
  if (location.hash.startsWith('#invite=') || location.hash.startsWith('#recover=')) {
    await authView();
    return;
  }
  try {
    me = await api('/me');
    await refreshCatalog();
    await navigate('home');
  } catch {
    await authView();
  }
})().catch(fail);
