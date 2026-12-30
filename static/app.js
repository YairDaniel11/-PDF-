/* מציג PDF מתקדם - ממשק ראשי.
   כל טקסט שמגיע מהשרת (שמות קבצים, קטעי חיפוש) נכנס לדף רק דרך textContent,
   אף פעם לא כ-HTML, כדי שקובץ עם שם או תוכן זדוני לא יוכל להריץ קוד. */
'use strict';

const $ = (id) => document.getElementById(id);
const state = {
  paths: [], editPaths: [], theme: 0, autoIndex: true, pdfjs: true,
  tree: [], files: [], favorites: new Set(), current: null,
  results: [], shown: 0, bookFilter: null, lastQuery: null,
  statusTimer: null, indexing: false,
  tabs: [], active: null, newTab: false, ctxFile: null,
};
const PAGE_SIZE = 150;

// ---------- עזרים ----------
function el(tag, props, ...children) {
  const e = document.createElement(tag);
  if (props) {
    for (const [k, v] of Object.entries(props)) {
      if (k === 'class') e.className = v;
      else if (k === 'text') e.textContent = v;
      else if (k === 'dataset') Object.assign(e.dataset, v);
      else if (k.startsWith('on')) e.addEventListener(k.slice(2), v);
      else if (v !== undefined && v !== null && v !== false) e.setAttribute(k, v === true ? '' : v);
    }
  }
  for (const c of children) if (c !== null && c !== undefined) e.append(c);
  return e;
}

async function api(url, data) {
  const opts = data === undefined ? {} : {
    method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(data),
  };
  const r = await fetch(url, opts);
  if (!r.ok) throw new Error(url + ' ' + r.status);
  return r.json();
}

function debounce(fn, ms) {
  let t;
  return (...a) => { clearTimeout(t); t = setTimeout(() => fn(...a), ms); };
}

function showModal(id, show = true) { $(id).classList.toggle('show', show); }
function anyModalOpen() { return document.querySelector('.modal-overlay.show:not(#loading)'); }

const STAR = 'M12 17.27L18.18 21l-1.64-7.03L22 9.24l-7.19-.61L12 2 9.19 8.63 2 9.24l5.46 4.73L5.82 21z';
function starIcon(id, path) {
  const ns = 'http://www.w3.org/2000/svg';
  const svg = document.createElementNS(ns, 'svg');
  svg.setAttribute('viewBox', '0 0 24 24');
  svg.setAttribute('width', '18'); svg.setAttribute('height', '18');
  svg.classList.add('tree-fav-icon');
  if (state.favorites.has(path)) svg.classList.add('active');
  const p = document.createElementNS(ns, 'path'); p.setAttribute('d', STAR); svg.append(p);
  const t = document.createElementNS(ns, 'title'); t.textContent = 'מועדפים'; svg.append(t);
  svg.addEventListener('click', (e) => { e.stopPropagation(); toggleFavorite(id, path, svg); });
  return svg;
}

function statusIcon(s) {
  if (s === 2) return el('span', { class: 'status-icon', title: 'ספר סרוק: אין טקסט לחיפוש', text: '🖼️' });
  if (s === 3) return el('span', { class: 'status-icon', title: 'לא ניתן לקרוא את הטקסט (פגום או מוגן)', text: '⚠️' });
  return el('span', { class: 'status-icon', text: '📄' });
}

// ---------- אתחול ----------
document.addEventListener('DOMContentLoaded', init);

async function init() {
  bindUi();
  setInterval(() => api('/api/heartbeat', {}).catch(() => {}), 5000);
  api('/api/heartbeat', {}).catch(() => {});
  try {
    const d = await api('/api/init');
    state.paths = d.paths; state.autoIndex = d.auto_index; state.pdfjs = d.pdfjs;
    setTheme(d.theme_mode);
  } catch (e) { return; }
  state.newTab = localStorage.getItem('new_tab') === '1';
  await Promise.all([loadFavorites(), loadTree()]);
  renderWelcome();
  loadSearchHistory();
  await restoreTabs();
  if (!state.paths.length) { $('first-run').hidden = false; return; }
  refreshLibrary(state.files.length === 0);
}

function bindUi() {
  $('btn-sidebar').addEventListener('click', () => $('sidebar').classList.toggle('collapsed'));
  $('btn-search').addEventListener('click', () => openSearch());
  $('btn-history').addEventListener('click', showHistory);
  $('btn-favorites').addEventListener('click', showFavorites);
  $('btn-refresh').addEventListener('click', () => refreshLibrary(true));
  $('btn-settings').addEventListener('click', () => openSettings());
  $('btn-read').addEventListener('click', () => toggleReadingMode(true));
  $('exit-read-btn').addEventListener('click', () => toggleReadingMode(false));
  $('resume-btn').addEventListener('click', resumeReading);
  $('btn-first-folder').addEventListener('click', () => openSettings(true));
  $('filter').addEventListener('input', debounce(renderTree, 180));
  $('filter').addEventListener('keydown', (e) => {
    if (e.key === 'Enter') { const first = $('tree').querySelector('.tree-item[data-id]'); if (first) first.click(); }
    if (e.key === 'Escape') { e.target.value = ''; renderTree(); }
  });
  $('idx-mini').addEventListener('click', () => openSearch());
  document.querySelectorAll('[data-close]').forEach((b) =>
    b.addEventListener('click', () => showModal(b.dataset.close, false)));
  document.querySelectorAll('.modal-overlay').forEach((m) => m.addEventListener('mousedown', (e) => {
    if (e.target === m && m.id !== 'loading') m.classList.remove('show');
  }));
  // חיפוש
  $('query').addEventListener('keydown', (e) => { if (e.key === 'Enter') doSearch(); });
  $('query').addEventListener('input', () => { if (!$('query').value) resetResults(); });
  $('btn-do-search').addEventListener('click', doSearch);
  ['opt-match', 'opt-combine', 'opt-scope'].forEach((id) =>
    $(id).addEventListener('change', () => { if ($('query').value.trim()) doSearch(); }));
  $('btn-stop-index').addEventListener('click', stopIndexing);
  // הגדרות
  $('btn-add-path').addEventListener('click', addPathDialog);
  $('btn-add-typed').addEventListener('click', addTypedPath);
  $('path-input').addEventListener('keydown', (e) => { if (e.key === 'Enter') addTypedPath(); });
  document.querySelectorAll('.theme-btn').forEach((b) =>
    b.addEventListener('click', () => setTheme(Number(b.dataset.theme))));
  $('btn-save-settings').addEventListener('click', saveSettings);
  $('btn-about').addEventListener('click', () => showModal('about-modal'));
  $('btn-clear-index').addEventListener('click', clearIndex);
  $('btn-backup').addEventListener('click', backupIndex);
  $('btn-ocr-folder').addEventListener('click', () => api('/api/ocr/folder', {}).catch(() => {}));
  $('btn-restore').addEventListener('click', restoreIndex);
  $('btn-problems').addEventListener('click', showProblems);
  $('btn-clear-history').addEventListener('click', clearHistory);

  document.querySelectorAll('#ctx-menu button').forEach((b) => b.addEventListener('click', () => onCtxAction(b.dataset.act)));
  document.addEventListener('mousedown', (e) => { if (!e.target.closest('#ctx-menu')) $('ctx-menu').hidden = true; });
  window.addEventListener('blur', () => { $('ctx-menu').hidden = true; });
  $('opt-combine').addEventListener('change', () => { $('near-box').hidden = $('opt-combine').value !== 'near'; });
  ['opt-spelling', 'opt-context', 'opt-distance'].forEach((id) =>
    $(id).addEventListener('change', () => { if ($('query').value.trim()) doSearch(); }));
  $('results-filter').addEventListener('input', debounce(() => renderResults(true), 150));
  document.addEventListener('keydown', globalKeys);
  document.addEventListener('fullscreenchange', () => {
    if (!document.fullscreenElement) document.body.classList.remove('reading-mode');
  });
  window.addEventListener('message', onFrameMessage);
}

function globalKeys(e) {
  if (e.key === 'Escape') {
    const open = anyModalOpen();
    if (open) { open.classList.remove('show'); e.preventDefault(); return; }
    if (document.body.classList.contains('reading-mode')) toggleReadingMode(false);
  }
  if ((e.ctrlKey || e.metaKey) && e.shiftKey && (e.key === 'F' || e.key === 'f')) { e.preventDefault(); openSearch(); }
  if (e.key === '/' && !anyModalOpen() && document.activeElement.tagName !== 'INPUT') {
    e.preventDefault(); $('filter').focus();
  }
  if (e.key === 'F11') { e.preventDefault(); toggleReadingMode(!document.body.classList.contains('reading-mode')); }
}

function onFrameMessage(e) {
  if (e.origin !== location.origin || !e.data) return;
  const m = e.data;
  if (m.type === 'keys') globalKeys(new KeyboardEvent('keydown', m));
  if (m.type === 'search-in-book' && state.current) openSearch(true);
}

// ---------- ספרייה ----------
function refreshLibrary(showLoading) {
  if (showLoading) {
    $('loading-text').textContent = 'סורק את התיקיות...';
    showModal('loading');
  }
  api('/api/scan', {}).then(() => pollStatus()).catch(() => showModal('loading', false));
}

async function pollStatus() {
  clearTimeout(state.statusTimer);
  let s;
  try { s = await api('/api/status'); } catch (e) { state.statusTimer = setTimeout(pollStatus, 3000); return; }
  const sc = s.scan, ix = s.index;
  if (sc.is_scanning) {
    $('loading-text').textContent = `סורק את התיקיות... (${sc.total_files} קבצים)`;
  } else if ($('loading').classList.contains('show') || state.scanWasRunning) {
    showModal('loading', false);
    await loadTree();
    renderWelcome();
  }
  state.scanWasRunning = sc.is_scanning;
  updateIndexUi(ix, s.counts);
  const busy = sc.is_scanning || ix.is_indexing;
  state.statusTimer = setTimeout(pollStatus, busy ? ($('search-modal').classList.contains('show') ? 700 : 1500) : 15000);
}

function updateIndexUi(ix, counts) {
  state.indexing = ix.is_indexing;
  state.counts = counts;
  const mini = $('idx-mini');
  if (ix.is_indexing && ix.total_files) {
    const pct = Math.floor((ix.processed / ix.total_files) * 100);
    const what = ix.ocr ? 'מזהה טקסט בספרים סרוקים' : 'מאנדקס';
    mini.hidden = false;
    mini.textContent = ix.ocr ? `זיהוי טקסט ${ix.processed}/${ix.total_files}` : `מאנדקס ${pct}%`;
    mini.title = `${what}: ${ix.processed} מתוך ${ix.total_files}`;
    $('idx-status').hidden = false;
    $('idx-bar').style.width = pct + '%';
    $('idx-msg').textContent = `${what}: ${ix.current || '...'} (${ix.processed}/${ix.total_files})`;
  } else {
    mini.hidden = true;
    $('idx-status').hidden = true;
  }
  const note = $('index-note');
  if (counts && counts.pending > 0) {
    note.hidden = false;
    note.textContent = ix.is_indexing
      ? `${counts.pending} ספרים עוד לא אונדקסו, ולכן עדיין לא מופיעים בחיפוש.`
      : `${counts.pending} ספרים עוד לא אונדקסו. `;
    if (!ix.is_indexing) {
      note.append(el('button', { class: 'btn btn-small', type: 'button', text: 'אנדקס עכשיו',
        onclick: () => api('/api/index/start', {}).then(pollStatus) }));
    }
  } else {
    note.hidden = true;
  }
}

async function loadTree() {
  try {
    const d = await api('/api/tree');
    state.tree = d.tree || [];
  } catch (e) { state.tree = []; }
  state.files = [];
  const walk = (nodes, folder) => nodes.forEach((n) => {
    if (n.type === 'folder') walk(n.children, n.path || folder);
    else state.files.push({ id: n.id, name: n.name, s: n.s, folder, path: folder + '/' + n.name, lname: n.name.toLowerCase() });
  });
  walk(state.tree, '');
  $('stats').textContent = state.files.length.toLocaleString('he-IL') + ' ספרים';
  renderTree();
  fillScopes();
}

function fileNode(f, showFolder) {
  const content = el('div', { class: 'tree-item-content' }, statusIcon(f.s));
  if (showFolder) {
    content.append(el('div', { class: 'col', style: 'gap:0;overflow:hidden' },
      el('span', { class: 'name', text: f.name }),
      el('span', { class: 'tree-sub', text: f.folder })));
  } else {
    content.append(el('span', { class: 'name', text: f.name, title: f.name }));
  }
  const row = el('div', { class: 'tree-item', tabindex: '0', dataset: { id: f.id } }, content, starIcon(f.id, f.path));
  if (state.current && state.current.id === f.id) row.classList.add('current');
  row.addEventListener('click', (e) => openBook(f.id, null, null, null, (e.ctrlKey || e.metaKey) ? true : undefined));
  row.addEventListener('auxclick', (e) => { if (e.button === 1) { e.preventDefault(); openBook(f.id, null, null, null, true); } });
  row.addEventListener('contextmenu', (e) => showCtxMenu(e, f));
  row.addEventListener('keydown', (e) => { if (e.key === 'Enter') openBook(f.id); });
  return row;
}

function renderTree() {
  const cont = $('tree');
  cont.textContent = '';
  const filter = $('filter').value.trim().toLowerCase();
  if (!state.paths.length) {
    cont.append(el('div', { class: 'tree-note', text: 'אין עדיין תיקיות. הוסף תיקייה בהגדרות.' }));
    return;
  }
  if (filter) {
    $('sidebar').classList.remove('collapsed');
    const words = filter.split(/\s+/);
    const matches = state.files.filter((f) => words.every((w) => f.lname.includes(w)));
    matches.slice(0, 400).forEach((f) => cont.append(fileNode(f, true)));
    if (!matches.length) cont.append(el('div', { class: 'tree-note', text: 'לא נמצא ספר בשם הזה.' }));
    if (matches.length > 400) cont.append(el('div', { class: 'tree-note', text: `ועוד ${matches.length - 400}... צמצם את החיפוש.` }));
    return;
  }
  drawLevel(state.tree, cont, state.tree.length === 1);
}

function sortNodes(nodes) {
  return nodes.slice().sort((a, b) => {
    if (a.type !== b.type) return a.type === 'folder' ? -1 : 1;
    return a.name.localeCompare(b.name, 'he', { numeric: true });
  });
}

// עץ "עצל": תוכן התיקייה נבנה רק כשפותחים אותה, כך שגם ספרייה של אלפי ספרים נטענת מהר.
function drawLevel(nodes, parent, openFirst) {
  sortNodes(nodes).forEach((n) => {
    if (n.type !== 'folder') {
      const f = state.files.find((x) => x.id === n.id);
      if (f) parent.append(fileNode(f, false));
      return;
    }
    const content = el('div', { class: 'tree-item-content' },
      el('span', { class: 'caret', text: '◂' }), el('span', { text: '📁' }),
      el('span', { class: 'name folder-name', text: n.name, title: n.path || n.name }));
    const row = el('div', { class: 'tree-item', tabindex: '0' }, content);
    const sub = el('div', { class: 'folder-content', hidden: true });
    let built = false;
    const toggle = () => {
      if (!built) { drawLevel(n.children, sub, false); built = true; }
      sub.hidden = !sub.hidden;
      row.classList.toggle('open', !sub.hidden);
    };
    row.addEventListener('click', toggle);
    row.addEventListener('keydown', (e) => { if (e.key === 'Enter') toggle(); });
    parent.append(row, sub);
    if (openFirst) toggle();
  });
}

function fillScopes() {
  const sel = $('opt-scope');
  const keep = sel.value;
  sel.textContent = '';
  sel.append(el('option', { value: '', text: 'בכל הספרייה' }));
  if (state.current) sel.append(el('option', { value: 'book', text: 'בספר הפתוח: ' + state.current.name }));
  const add = (nodes, depth) => sortNodes(nodes).forEach((n) => {
    if (n.type !== 'folder') return;
    sel.append(el('option', { value: n.path, text: '\u00a0\u00a0'.repeat(depth) + '📁 ' + n.name }));
    if (depth < 1) add(n.children, depth + 1);
  });
  add(state.tree, 0);
  if ([...sel.options].some((o) => o.value === keep)) sel.value = keep;
}

// ---------- פתיחת ספר ולשוניות ----------
function viewerUrl(id, page, q, combine, info) {
  if (!state.pdfjs) return `/file/${id}#page=${page}`;
  const params = new URLSearchParams({ id, page, theme: state.theme });
  if (info && info.reversed) params.set('rev', '1');
  if (q) { params.set('q', q); params.set('combine', combine || 'phrase'); }
  return '/viewer?' + params.toString();
}

async function openBook(id, page, q, combine, inNewTab) {
  let info;
  try { info = await api('/api/book/' + id); } catch (e) {
    alert('הספר לא נמצא. ייתכן שהוא נמחק או הועבר. מומלץ לסרוק את הספרייה מחדש.');
    return;
  }
  showModal('search-modal', false);
  showModal('list-modal', false);
  const pg = page || info.last_page || 1;
  let tab = state.tabs.find((t) => t.id === id);
  if (!tab) {
    const useNew = inNewTab ?? state.newTab;
    tab = (!useNew && state.tabs.length) ? state.tabs.find((t) => t === state.active) : null;
    if (tab) { tab.id = id; tab.name = info.name; } else {
      tab = { id, name: info.name, frame: null };
      state.tabs.push(tab);
    }
    tab.url = viewerUrl(id, pg, q, combine, info);
    tab.loaded = false;
  } else if (page || q) {
    tab.url = viewerUrl(id, pg, q, combine, info);
    tab.loaded = false;
  }
  tab.info = info;
  activateTab(tab);
  api('/api/history/log', { id, page: pg }).catch(() => {});
  saveTabs();
}

function activateTab(tab) {
  state.active = tab;
  state.current = tab.info || { id: tab.id, name: tab.name };
  $('welcome').hidden = true;
  const frames = $('frames');
  frames.hidden = false;
  if (!tab.frame) {
    tab.frame = el('iframe', { title: 'מציג הספר' });
    frames.append(tab.frame);
  }
  if (!tab.loaded) {
    tab.loaded = true;
    if (tab.url) tab.frame.src = tab.url;
    else api('/api/book/' + tab.id).then((info) => { tab.info = info; tab.frame.src = viewerUrl(tab.id, info.last_page || 1, null, null, info); })
      .catch(() => { tab.frame.src = viewerUrl(tab.id, 1); });
  }
  state.tabs.forEach((t) => { if (t.frame) t.frame.hidden = t !== tab; });
  document.title = tab.name + ' - מציג PDF מתקדם';
  document.querySelectorAll('.tree-item.current').forEach((r) => r.classList.remove('current'));
  document.querySelectorAll(`.tree-item[data-id="${tab.id}"]`).forEach((r) => r.classList.add('current'));
  renderTabs();
  fillScopes();
  try { tab.frame.contentWindow.focus(); } catch (e) { /* */ }
}

function closeTab(tab) {
  const i = state.tabs.indexOf(tab);
  if (i < 0) return;
  if (tab.frame) tab.frame.remove();
  state.tabs.splice(i, 1);
  if (state.active === tab) {
    const next = state.tabs[i] || state.tabs[i - 1];
    if (next) activateTab(next); else {
      state.active = null; state.current = null;
      $('frames').hidden = true; $('welcome').hidden = false;
      document.title = 'מציג PDF מתקדם';
      renderWelcome(); renderTabs(); fillScopes();
    }
  } else renderTabs();
  saveTabs();
}

function renderTabs() {
  const bar = $('tabs');
  bar.textContent = '';
  bar.hidden = state.tabs.length < 2 && !state.newTab;
  state.tabs.forEach((t) => {
    const close = el('button', { class: 'tclose', type: 'button', title: 'סגירת הלשונית', text: '×' });
    close.addEventListener('click', (e) => { e.stopPropagation(); closeTab(t); });
    const tab = el('div', { class: 'tab' + (t === state.active ? ' active' : ''), title: t.name },
      el('span', { class: 'tname', text: t.name }), close);
    tab.addEventListener('click', () => activateTab(t));
    tab.addEventListener('auxclick', (e) => { if (e.button === 1) closeTab(t); });
    bar.append(tab);
  });
}

function saveTabs() {
  localStorage.setItem('tabs', JSON.stringify({
    ids: state.tabs.map((t) => t.id), active: state.active ? state.active.id : null }));
}

async function restoreTabs() {
  let saved;
  try { saved = JSON.parse(localStorage.getItem('tabs') || 'null'); } catch (e) { saved = null; }
  if (!saved || !saved.ids || !saved.ids.length) return;
  const known = new Set(state.files.map((f) => f.id));
  for (const id of saved.ids) {
    if (!known.has(id)) continue;
    const f = state.files.find((x) => x.id === id);
    state.tabs.push({ id, name: f.name, frame: null, loaded: false });
  }
  if (!state.tabs.length) return;
  const act = state.tabs.find((t) => t.id === saved.active) || state.tabs[0];
  try { act.info = await api('/api/book/' + act.id); } catch (e) { /* */ }
  act.url = viewerUrl(act.id, (act.info && act.info.last_page) || 1, null, null, act.info);
  // לשוניות לא פעילות נטענות רק כשעוברים אליהן, ואז בעמוד האחרון שנקרא
  state.tabs.forEach((t) => { if (t !== act) t.url = null; });
  activateTab(act);
}

async function renderWelcome() {
  const recent = $('recent');
  recent.textContent = '';
  let hist = [];
  try { hist = await api('/api/history'); } catch (e) { /* */ }
  const live = hist.filter((h) => h.id);
  $('resume-btn').hidden = !live.length;
  if (live.length) {
    $('resume-btn').textContent = `המשך קריאה: ${live[0].name}` + (live[0].page > 1 ? ` (עמוד ${live[0].page})` : '');
  }
  live.slice(1, 9).forEach((h) => recent.append(el('button', { class: 'recent-item', type: 'button', onclick: () => openBook(h.id) },
    el('div', { text: h.name }), el('div', { class: 'sub', text: (h.page > 1 ? `עמוד ${h.page} · ` : '') + h.folder }))));
}

async function resumeReading() {
  const hist = await api('/api/history');
  const h = hist.find((x) => x.id);
  if (h) openBook(h.id);
}

// ---------- היסטוריית חיפושים ----------
function loadSearchHistory() {
  let arr = [];
  try { arr = JSON.parse(localStorage.getItem('search_history') || '[]'); } catch (e) { /* */ }
  const dl = $('search-history');
  dl.textContent = '';
  arr.forEach((q) => dl.append(el('option', { value: q })));
  return arr;
}

function addSearchHistory(q) {
  const arr = loadSearchHistory().filter((x) => x !== q);
  arr.unshift(q);
  localStorage.setItem('search_history', JSON.stringify(arr.slice(0, 30)));
  loadSearchHistory();
}

// ---------- תפריט לחיצה ימנית על ספר ----------
function showCtxMenu(e, f) {
  e.preventDefault();
  state.ctxFile = f;
  const m = $('ctx-menu');
  m.hidden = false;
  const w = m.offsetWidth, h = m.offsetHeight;
  m.style.left = Math.min(e.clientX, innerWidth - w - 4) + 'px';
  m.style.top = Math.min(e.clientY, innerHeight - h - 4) + 'px';
}

function onCtxAction(act) {
  const f = state.ctxFile;
  $('ctx-menu').hidden = true;
  if (!f) return;
  if (act === 'open') openBook(f.id);
  if (act === 'tab') openBook(f.id, null, null, null, true);
  if (act === 'search') openBook(f.id).then(() => openSearch(true));
  if (act === 'fav') toggleFavorite(f.id, f.path, null);
  if (act === 'reveal') api('/api/reveal', { id: f.id }).catch(() => alert('לא ניתן לפתוח את התיקייה.'));
}

function toggleReadingMode(on) {
  if (on) {
    document.body.classList.add('reading-mode');
    document.documentElement.requestFullscreen().catch(() => {});
  } else {
    if (document.fullscreenElement) document.exitFullscreen().catch(() => {});
    document.body.classList.remove('reading-mode');
  }
}

// ---------- מועדפים והיסטוריה ----------
async function loadFavorites() {
  try {
    const arr = await api('/api/favorites');
    state.favorites = new Set(arr.map((x) => x.path));
  } catch (e) { /* */ }
}

async function toggleFavorite(id, path, icon, row) {
  const res = await api('/api/favorites/toggle', id ? { id } : { path });
  if (res.added) state.favorites.add(path); else state.favorites.delete(path);
  document.querySelectorAll(`.tree-item[data-id="${id}"] .tree-fav-icon`).forEach((i) => i.classList.toggle('active', res.added));
  if (icon) icon.classList.toggle('active', res.added);
  if (row && !res.added) row.remove();
}

async function showFavorites() {
  const arr = await api('/api/favorites');
  renderList('מועדפים', arr, 'לא נוספו מועדפים', (item, row) =>
    toggleFavorite(item.id, item.path, null, row));
  $('btn-clear-history').hidden = true;
}

async function showHistory() {
  const arr = await api('/api/history');
  renderList('היסטוריית קריאה', arr, 'עוד לא נפתחו ספרים', async (item, row) => {
    await api('/api/history/remove', { path: item.path });
    row.remove();
  });
  $('btn-clear-history').hidden = !arr.length;
}

function renderList(title, arr, emptyText, onRemove) {
  $('list-title').textContent = title;
  const list = $('list-content');
  list.textContent = '';
  if (!arr.length) list.append(el('div', { class: 'empty', text: emptyText }));
  arr.forEach((item) => {
    const meta = item.id ? ((item.page > 1 ? `עמוד ${item.page} · ` : '') + item.folder) : 'הקובץ כבר לא נמצא בספרייה';
    const row = el('div', { class: 'list-row' + (item.id ? '' : ' gone'), tabindex: '0' },
      el('div', { class: 'col', style: 'gap:2px;overflow:hidden' },
        el('span', { text: '📄 ' + item.name }), el('span', { class: 'meta', text: meta })));
    const x = el('button', { class: 'x-btn', type: 'button', title: 'הסרה מהרשימה', text: '✕' });
    x.addEventListener('click', (e) => { e.stopPropagation(); onRemove(item, row); });
    row.append(x);
    if (item.id) row.addEventListener('click', () => openBook(item.id));
    list.append(row);
  });
  showModal('list-modal');
}

async function clearHistory() {
  if (!confirm('למחוק את כל היסטוריית הקריאה?')) return;
  await api('/api/history/clear', {});
  showHistory();
  renderWelcome();
}

// ---------- חיפוש בתוכן ----------
function openSearch(inBook) {
  showModal('search-modal');
  fillScopes();
  if (inBook && state.current) $('opt-scope').value = 'book';
  setTimeout(() => { $('query').focus(); $('query').select(); }, 50);
  pollStatus();
}

function resetResults() {
  $('results').textContent = '';
  $('results').append(el('div', { class: 'empty', text: 'התוצאות יופיעו כאן...' }));
  $('results-count').textContent = '';
  $('book-filters').hidden = true;
}

async function doSearch() {
  const q = $('query').value.trim();
  if (q.length < 2) return;
  const match = $('opt-match').value, combine = $('opt-combine').value, scope = $('opt-scope').value;
  const params = new URLSearchParams({ q, match, combine, context: $('opt-context').value });
  if (combine === 'near') params.set('distance', $('opt-distance').value || '10');
  if ($('opt-spelling').checked) params.set('spelling', '1');
  addSearchHistory(q);
  if (scope === 'book' && state.current) params.set('file', state.current.id);
  else if (scope) params.set('scope', scope);
  const out = $('results');
  out.textContent = '';
  out.append(el('div', { class: 'empty', text: 'מחפש...' }));
  let res;
  try { res = await api('/api/search?' + params.toString()); } catch (e) {
    out.textContent = '';
    out.append(el('div', { class: 'empty', text: 'שגיאה בחיבור לשרת החיפוש.' }));
    return;
  }
  state.results = res.results;
  state.lastQuery = { q, combine };
  state.bookFilter = null;
  $('results-count').textContent = res.total ? `${res.total.toLocaleString('he-IL')}${res.truncated ? '+' : ''} תוצאות` : '';
  $('results-filter').value = '';
  $('results-filter').hidden = res.total < 2;
  renderBookTags();
  renderResults(true);
  if (res.truncated) {
    $('results').prepend(el('div', { class: 'index-note', text: 'יש יותר מדי תוצאות, ומוצגות רק הראשונות. כדאי לצמצם את החיפוש או לבחור תיקייה.' }));
  }
}

function renderBookTags() {
  const flt = $('book-filters');
  flt.textContent = '';
  const books = new Map();
  state.results.forEach((r) => {
    const b = books.get(r.id) || { name: r.name, c: 0 };
    b.c++; books.set(r.id, b);
  });
  flt.hidden = books.size < 2;
  const all = el('div', { class: 'book-tag active', text: 'הכל' });
  all.addEventListener('click', () => { state.bookFilter = null; setActiveTag(all); renderResults(true); });
  flt.append(all);
  books.forEach((b, id) => {
    const t = el('div', { class: 'book-tag', title: b.name }, el('b', { text: String(b.c) }), b.name);
    t.addEventListener('click', () => { state.bookFilter = id; setActiveTag(t); renderResults(true); });
    flt.append(t);
  });
}

function setActiveTag(t) {
  document.querySelectorAll('.book-tag').forEach((x) => x.classList.remove('active'));
  t.classList.add('active');
}

function renderResults(reset) {
  const out = $('results');
  if (reset) { out.textContent = ''; state.shown = 0; }
  out.querySelector('.more-btn')?.remove();
  let list = state.bookFilter ? state.results.filter((r) => r.id === state.bookFilter) : state.results;
  const nf = $('results-filter').value.trim().toLowerCase();
  if (nf) list = list.filter((r) => r.name.toLowerCase().includes(nf) || r.folder.toLowerCase().includes(nf));
  if (!list.length) {
    out.append(el('div', { class: 'empty', text: state.indexing ? 'לא נמצאו תוצאות (האינדוקס עדיין רץ, נסה שוב בעוד רגע).' : 'לא נמצאו תוצאות. נסה מילה אחרת או התאמה רחבה יותר.' }));
    return;
  }
  list.slice(state.shown, state.shown + PAGE_SIZE).forEach((r) => out.append(resultCard(r)));
  state.shown += PAGE_SIZE;
  if (state.shown < list.length) {
    out.append(el('button', { class: 'btn more-btn', type: 'button', text: `הצג עוד (${list.length - state.shown})`,
      onclick: () => renderResults(false) }));
  }
}

function resultCard(r) {
  const snip = el('div', { class: 'snippet' });
  r.snippet.forEach(([t, hit]) => snip.append(hit ? el('mark', { text: t }) : t));
  const box = el('div', { class: 'preview-box' });
  const open = () => openBook(r.id, r.page, state.lastQuery.q, state.lastQuery.combine);
  const actions = el('div', { class: 'preview-actions' },
    el('button', { class: 'btn btn-primary btn-small', type: 'button', text: 'פתח את הספר בעמוד הזה', onclick: (e) => { e.stopPropagation(); open(); } }),
    el('button', { class: 'btn btn-small', type: 'button', text: 'סגירת התצוגה', onclick: (e) => { e.stopPropagation(); card.classList.remove('expanded'); } }));
  const card = el('div', { class: 'result-card', tabindex: '0' },
    el('div', { class: 'result-head' },
      el('div', { class: 'result-title', text: r.name }),
      el('div', { class: 'page-pill', text: 'עמוד ' + r.page })),
    el('div', { class: 'folder-path', text: '📁 ' + r.folder }),
    snip, actions, box);
  card.addEventListener('dblclick', (e) => { e.preventDefault(); open(); });
  card.addEventListener('keydown', (e) => { if (e.key === 'Enter') open(); });
  // לחיצה על כרטיס פתוח לא סוגרת אותו, כדי שלחיצה כפולה לא תזיז את הכרטיס מתחת לעכבר
  card.addEventListener('click', () => {
    if (card.classList.contains('expanded')) return;
    document.querySelectorAll('.result-card.expanded').forEach((c) => c.classList.remove('expanded'));
    card.classList.add('expanded');
    if (!box.firstChild) {
      const p = new URLSearchParams({ q: state.lastQuery.q, combine: state.lastQuery.combine });
      box.append(el('img', { src: `/api/preview/${r.id}/${r.page}?${p}`, alt: 'תצוגה מקדימה של העמוד', loading: 'lazy' }));
    }
  });
  return card;
}

function stopIndexing() {
  $('idx-msg').textContent = 'עוצר...';
  api('/api/index/stop', {}).then(pollStatus);
}

// ---------- הגדרות ----------
function openSettings(addNow) {
  state.editPaths = [...state.paths];
  $('opt-auto-index').checked = state.autoIndex;
  $('opt-new-tab').checked = state.newTab;
  loadOcr();
  renderPaths();
  highlightTheme();
  showModal('settings-modal');
  if (addNow) addPathDialog();
}

function renderPaths() {
  const ul = $('paths');
  ul.textContent = '';
  if (!state.editPaths.length) ul.append(el('li', { class: 'empty', text: 'לא נבחרו תיקיות' }));
  state.editPaths.forEach((p, i) => {
    const x = el('button', { class: 'x-btn', type: 'button', title: 'הסרה', text: '✕' });
    x.addEventListener('click', () => { state.editPaths.splice(i, 1); renderPaths(); });
    ul.append(el('li', null, el('span', { dir: 'ltr', text: p }), x));
  });
}

async function addPathDialog() {
  const d = await api('/api/browse', {});
  if (d.status === 'ok' && !state.editPaths.includes(d.path)) { state.editPaths.push(d.path); renderPaths(); }
}

async function addTypedPath() {
  const v = $('path-input').value.trim();
  if (!v) return;
  const d = await api('/api/check_path', { path: v });
  if (!d.ok) { alert('התיקייה לא נמצאה. בדוק את הנתיב.'); return; }
  if (!state.editPaths.includes(d.path)) state.editPaths.push(d.path);
  $('path-input').value = '';
  renderPaths();
}

function highlightTheme() {
  document.querySelectorAll('.theme-btn').forEach((b) => b.classList.toggle('active', Number(b.dataset.theme) === state.theme));
}

function setTheme(m) {
  state.theme = m;
  document.body.classList.remove('theme-1', 'theme-2');
  if (m) document.body.classList.add('theme-' + m);
  highlightTheme();
  state.tabs.forEach((t) => {
    try { if (t.frame && t.frame.contentWindow.setViewerTheme) t.frame.contentWindow.setViewerTheme(m); } catch (e) { /* */ }
    if (t.url) t.url = t.url.replace(/theme=\d/, 'theme=' + m);
  });
}

async function saveSettings() {
  const settings = { paths: state.editPaths, theme_mode: state.theme, auto_index: $('opt-auto-index').checked,
    ocr_enabled: $('opt-ocr').checked };
  if (selectedOcrModel()) settings.ocr_lang = selectedOcrModel();
  const res = await api('/api/settings', settings);
  setTimeout(pollStatus, 800);
  state.paths = res.paths;
  state.autoIndex = $('opt-auto-index').checked;
  state.newTab = $('opt-new-tab').checked;
  localStorage.setItem('new_tab', state.newTab ? '1' : '0');
  renderTabs();
  showModal('settings-modal', false);
  $('first-run').hidden = state.paths.length > 0;
  if (res.rescan) refreshLibrary(true);
}

async function clearIndex() {
  if (!confirm('למחוק את כל נתוני החיפוש ולבנות אותם מחדש? זה עלול לקחת זמן בספרייה גדולה.')) return;
  await api('/api/index/clear', {});
  showModal('settings-modal', false);
  setTimeout(() => refreshLibrary(false), 1500);
}

async function showProblems() {
  const arr = await api('/api/problems');
  const list = $('problems-content');
  list.textContent = '';
  if (!arr.length) list.append(el('div', { class: 'empty', text: 'כל הספרים שאונדקסו נמצאים בחיפוש.' }));
  arr.forEach((f) => {
    const why = f.status === 2 ? 'ספר סרוק, אין שכבת טקסט' : ('לא נקרא: ' + (f.error || 'שגיאה'));
    const row = el('div', { class: 'list-row', tabindex: '0' },
      el('div', { class: 'col', style: 'gap:2px;overflow:hidden' },
        el('span', { text: (f.status === 2 ? '🖼️ ' : '⚠️ ') + f.filename }),
        el('span', { class: 'meta', text: why + ' · ' + f.folder })));
    row.addEventListener('click', () => { showModal('problems-modal', false); showModal('settings-modal', false); openBook(f.id); });
    list.append(row);
  });
  showModal('problems-modal');
}

async function backupIndex() {
  const st = $('backup-status');
  st.textContent = 'בוחר מקום לשמירה...';
  const r = await api('/api/backup', {});
  st.textContent = r.status === 'ok' ? 'הגיבוי נשמר: ' + r.path : r.status === 'cancel' ? '' : 'הגיבוי נכשל: ' + (r.message || '');
}

async function restoreIndex() {
  if (!confirm('השחזור יחליף את האינדקס, המועדפים וההיסטוריה הנוכחיים בתוכן הגיבוי. להמשיך?')) return;
  const st = $('backup-status');
  st.textContent = 'בוחר קובץ גיבוי...';
  const r = await api('/api/restore', {});
  if (r.status === 'ok') {
    st.textContent = 'השחזור הושלם.';
    await loadFavorites();
    refreshLibrary(true);
  } else st.textContent = r.status === 'cancel' ? '' : 'השחזור נכשל: ' + (r.message || '');
}

// ---------- זיהוי טקסט (OCR) ----------
async function loadOcr() {
  let o;
  try { o = await api('/api/ocr'); } catch (e) { return; }
  $('opt-ocr').checked = o.enabled;
  const box = $('ocr-models');
  box.textContent = '';
  const entries = o.models.map((m) => ({ ...m, custom: false }))
    .concat(o.extra.map((x) => ({ name: x, title: x, desc: 'קובץ שהוספת', installed: true, custom: true })));
  entries.forEach((m) => {
    const radio = el('input', { type: 'radio', name: 'ocr-model', value: m.name, disabled: !m.installed });
    radio.checked = m.name === o.lang && m.installed;
    const row = el('label', { class: 'ocr-model' + (m.installed ? '' : ' off') }, radio,
      el('span', { class: 'grow' }, el('b', { text: m.title }), ' · ', el('span', { class: 'muted', text: m.desc })));
    if (!m.installed) {
      const dl = el('button', { class: 'btn btn-small', type: 'button', text: `הורדה (${m.mb} מגה)` });
      dl.addEventListener('click', (e) => { e.preventDefault(); downloadOcr(m.name, dl); });
      row.append(dl);
    }
    box.append(row);
  });
  const any = entries.some((m) => m.installed);
  $('ocr-state').textContent = any ? '' : 'עוד לא הורד אף מודל. מומלץ "דפוס ישן" לספרים סרוקים.';
}

function selectedOcrModel() {
  const r = document.querySelector('input[name="ocr-model"]:checked');
  return r ? r.value : '';
}

async function downloadOcr(name, btn) {
  btn.disabled = true;
  btn.textContent = 'מוריד...';
  try {
    const r = await api('/api/ocr/download', { lang: name });
    if (r.status !== 'ok') { $('ocr-state').textContent = r.message || 'ההורדה נכשלה.'; btn.disabled = false; btn.textContent = 'נסה שוב'; return; }
    await loadOcr();
    const radio = document.querySelector(`input[name="ocr-model"][value="${name}"]`);
    if (radio) radio.checked = true;
    $('opt-ocr').checked = true;
  } catch (e) {
    $('ocr-state').textContent = 'ההורדה נכשלה.';
    btn.disabled = false;
    btn.textContent = 'נסה שוב';
  }
}
