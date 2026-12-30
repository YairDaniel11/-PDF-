// מציג הספרים, מבוסס PDF.js (נטען מקומית, בלי אינטרנט).
// מקבל בכתובת: id, page, q (מילות חיפוש לסימון), combine, theme.
import '/static/vendor/pdfjs/pdf.min.mjs';

const pdfjsLib = globalThis.pdfjsLib;
const V = '/static/vendor/pdfjs/';
pdfjsLib.GlobalWorkerOptions.workerSrc = V + 'pdf.worker.min.mjs';
const viewerLib = await import(V + 'pdf_viewer.mjs');

const $ = (id) => document.getElementById(id);
const params = new URLSearchParams(location.search);
const fileId = Number(params.get('id'));
const startPage = Math.max(1, Number(params.get('page')) || 1);
const query = params.get('q') || '';
const combine = params.get('combine') || 'phrase';
// ספר שהטקסט שלו שמור הפוך: מחפשים גם את המחרוזת ההפוכה
const reversedText = params.get('rev') === '1';
const withReversed = (q) => {
  const arr = (Array.isArray(q) ? q : [q]).filter(Boolean);
  return reversedText ? arr.concat(arr.map((t) => [...t].reverse().join(''))) : (Array.isArray(q) ? arr : q);
};

window.setViewerTheme = (m) => {
  document.body.classList.remove('t-1', 't-2');
  if (m) document.body.classList.add('t-' + m);
};
window.setViewerTheme(Number(params.get('theme')) || 0);
$('viewerContainer').setAttribute('dir', 'ltr');

const eventBus = new viewerLib.EventBus();
const linkService = new viewerLib.PDFLinkService({ eventBus, externalLinkTarget: viewerLib.LinkTarget.BLANK, externalLinkRel: 'noopener noreferrer nofollow' });
const findController = new viewerLib.PDFFindController({ eventBus, linkService });
const pdfViewer = new viewerLib.PDFViewer({
  container: $('viewerContainer'), viewer: $('viewer'), eventBus, linkService, findController,
  removePageBorders: true, maxCanvasPixels: 16777216,
});
linkService.setViewer(pdfViewer);

// ---------- טעינה ----------
function message(text, progress) {
  const m = $('v-msg');
  m.hidden = !text;
  m.textContent = text || '';
  if (progress !== undefined) {
    const bar = document.createElement('div');
    bar.className = 'bar';
    const fill = document.createElement('div');
    fill.style.width = Math.round(progress * 100) + '%';
    bar.append(fill);
    m.append(bar);
  }
}

let pdfDocument = null;
async function load() {
  message('טוען את הספר...', 0);
  const task = pdfjsLib.getDocument({
    url: '/file/' + fileId,
    cMapUrl: V + 'cmaps/', cMapPacked: true,
    standardFontDataUrl: V + 'standard_fonts/',
    wasmUrl: V + 'wasm/', iccUrl: V + 'iccs/',
    isEvalSupported: false, enableXfa: false,
  });
  task.onProgress = ({ loaded, total }) => { if (total) message('טוען את הספר...', loaded / total); };
  task.onPassword = () => message('הקובץ מוגן בסיסמה ואי אפשר לפתוח אותו כאן.');
  try {
    pdfDocument = await task.promise;
  } catch (e) {
    message('לא ניתן לפתוח את הקובץ. ייתכן שהוא פגום, נמחק או הועבר.');
    return;
  }
  message('');
  pdfViewer.setDocument(pdfDocument);
  linkService.setDocument(pdfDocument, null);
  $('v-total').textContent = '/ ' + pdfDocument.numPages;
  pdfDocument.getMetadata().then(({ info }) => {
    if (info && info.Title) $('v-title').textContent = info.Title;
  }).catch(() => {});
  buildOutline();
}

eventBus.on('pagesinit', () => {
  console.log('pagesinit', startPage, JSON.stringify(query));
  pdfViewer.currentScaleValue = localStorage.getItem('zoom') || 'page-width';
  pdfViewer.currentPageNumber = Math.min(startPage, pdfDocument.numPages);
  if (query) {
    const words = combine === 'phrase' ? query : query.split(/\s+/).filter(Boolean);
    $('v-find').value = query;
    runFind('', words);
  }
  $('viewerContainer').focus();
});

// ---------- עמודים ----------
let saveTimer = null;
eventBus.on('pagechanging', ({ pageNumber }) => {
  $('v-page').value = pageNumber;
  clearTimeout(saveTimer);
  saveTimer = setTimeout(() => {
    fetch('/api/history/log', { method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ id: fileId, page: pageNumber }) }).catch(() => {});
  }, 1200);
});
$('v-prev').addEventListener('click', () => pdfViewer.previousPage());
$('v-next').addEventListener('click', () => pdfViewer.nextPage());
$('v-page').addEventListener('change', (e) => {
  const n = parseInt(e.target.value, 10);
  if (pdfDocument && n >= 1 && n <= pdfDocument.numPages) pdfViewer.currentPageNumber = n;
  else e.target.value = pdfViewer.currentPageNumber;
});
$('v-page').addEventListener('focus', (e) => e.target.select());

// ---------- זום ----------
eventBus.on('scalechanging', ({ presetValue, scale }) => {
  const sel = $('v-zoom');
  if (presetValue && [...sel.options].some((o) => o.value === presetValue)) {
    sel.value = presetValue;
  } else {
    const custom = sel.querySelector('option[value="custom"]');
    custom.hidden = false;
    custom.textContent = Math.round(scale * 100) + '%';
    sel.value = 'custom';
  }
});
$('v-zoom').addEventListener('change', (e) => {
  if (e.target.value === 'custom') return;
  pdfViewer.currentScaleValue = e.target.value;
  localStorage.setItem('zoom', e.target.value);
});
const zoomBy = (steps) => {
  if (steps > 0) pdfViewer.increaseScale({ steps }); else pdfViewer.decreaseScale({ steps: -steps });
  localStorage.setItem('zoom', String(pdfViewer.currentScale));
};
$('v-zoom-in').addEventListener('click', () => zoomBy(1));
$('v-zoom-out').addEventListener('click', () => zoomBy(-1));
$('v-rotate').addEventListener('click', () => { pdfViewer.pagesRotation = (pdfViewer.pagesRotation + 90) % 360; });
$('v-spread').addEventListener('click', (e) => {
  const on = pdfViewer.spreadMode !== viewerLib.SpreadMode.ODD;
  pdfViewer.spreadMode = on ? viewerLib.SpreadMode.ODD : viewerLib.SpreadMode.NONE;
  e.currentTarget.classList.toggle('on', on);
});
$('viewerContainer').addEventListener('wheel', (e) => {
  if (!e.ctrlKey) return;
  e.preventDefault();
  zoomBy(e.deltaY < 0 ? 1 : -1);
}, { passive: false });

// ---------- חיפוש בתוך הספר ----------
// matchDiacritics: false = חיפוש בלי ניקוד מוצא גם טקסט מנוקד.
function runFind(type, q, previous) {
  eventBus.dispatch('find', {
    source: null, type, query: withReversed(q ?? $('v-find').value), caseSensitive: false, entireWord: false,
    highlightAll: true, findPrevious: !!previous, matchDiacritics: false,
  });
}
let findDebounce = null;
$('v-find').addEventListener('input', () => {
  clearTimeout(findDebounce);
  findDebounce = setTimeout(() => runFind(''), 250);
});
$('v-find').addEventListener('keydown', (e) => {
  if (e.key === 'Enter') { e.preventDefault(); runFind('again', undefined, e.shiftKey); }
  if (e.key === 'Escape') {
    e.target.value = '';
    eventBus.dispatch('findbarclose', { source: null });
    $('v-find-count').textContent = '';
    $('viewerContainer').focus();
  }
});
$('v-find-next').addEventListener('click', () => runFind('again', undefined, false));
$('v-find-prev').addEventListener('click', () => runFind('again', undefined, true));
eventBus.on('updatefindmatchescount', ({ matchesCount }) => showCount(matchesCount));
eventBus.on('updatefindcontrolstate', ({ state, matchesCount }) => {
  if (state === viewerLib.FindState.NOT_FOUND) $('v-find-count').textContent = 'לא נמצא';
  else showCount(matchesCount);
});
eventBus.on('updatefindcontrolstate', (e) => console.log('findstate', e.state, JSON.stringify(e.matchesCount)));
function showCount(mc) {
  if (!mc || !mc.total) return;
  $('v-find-count').textContent = `${mc.current} מתוך ${mc.total}`;
}

// ---------- תוכן עניינים ----------
async function buildOutline() {
  const tree = $('outline-tree');
  tree.textContent = '';
  let outline = null;
  try { outline = await pdfDocument.getOutline(); } catch (e) { /* */ }
  if (!outline || !outline.length) {
    const d = document.createElement('div');
    d.className = 'ol-empty';
    d.textContent = 'לספר הזה אין תוכן עניינים מובנה.';
    tree.append(d);
    return;
  }
  const draw = (items, parent, depth) => items.forEach((it) => {
    const row = document.createElement('div');
    row.className = 'ol-item';
    const caret = document.createElement('span');
    caret.className = 'ol-caret';
    const label = document.createElement('span');
    label.textContent = it.title || '—';
    row.append(caret, label);
    parent.append(row);
    let kids = null;
    if (it.items && it.items.length) {
      kids = document.createElement('div');
      kids.className = 'ol-kids';
      kids.hidden = depth > 0;
      caret.textContent = kids.hidden ? '◂' : '▾';
      draw(it.items, kids, depth + 1);
      parent.append(kids);
      caret.addEventListener('click', (e) => {
        e.stopPropagation();
        kids.hidden = !kids.hidden;
        caret.textContent = kids.hidden ? '◂' : '▾';
      });
    }
    row.addEventListener('click', () => {
      if (it.dest) linkService.goToDestination(it.dest);
      else if (it.url) window.open(it.url, '_blank', 'noopener');
    });
  });
  draw(outline, tree, 0);
  if (localStorage.getItem('outline') === '1') toggleOutline(true);
}
function toggleOutline(force) {
  const ol = $('outline');
  const show = force ?? ol.hidden;
  ol.hidden = !show;
  document.body.classList.toggle('outline-open', show);
  $('v-outline').classList.toggle('on', show);
  localStorage.setItem('outline', show ? '1' : '0');
}
$('v-outline').addEventListener('click', () => toggleOutline());

// ---------- מקלדת ----------
window.addEventListener('keydown', (e) => {
  const inInput = e.target.tagName === 'INPUT';
  if ((e.ctrlKey || e.metaKey) && !e.shiftKey && (e.key === 'f' || e.key === 'F')) {
    e.preventDefault(); $('v-find').focus(); $('v-find').select(); return;
  }
  if ((e.ctrlKey || e.metaKey) && (e.key === '+' || e.key === '=')) { e.preventDefault(); zoomBy(1); return; }
  if ((e.ctrlKey || e.metaKey) && e.key === '-') { e.preventDefault(); zoomBy(-1); return; }
  if ((e.ctrlKey || e.metaKey) && e.key === '0') { e.preventDefault(); pdfViewer.currentScaleValue = 'page-width'; return; }
  if (!inInput && pdfDocument) {
    if (e.key === 'Home' && e.ctrlKey) { pdfViewer.currentPageNumber = 1; e.preventDefault(); return; }
    if (e.key === 'End' && e.ctrlKey) { pdfViewer.currentPageNumber = pdfDocument.numPages; e.preventDefault(); return; }
  }
  // מקשים של החלון הראשי (מסך מלא, יציאה, חיפוש בספרייה)
  const forward = e.key === 'F11' || (e.key === 'Escape' && !inInput) ||
    ((e.ctrlKey || e.metaKey) && e.shiftKey && (e.key === 'F' || e.key === 'f'));
  if (forward && window.parent !== window) {
    e.preventDefault();
    window.parent.postMessage({ type: 'keys', key: e.key, ctrlKey: e.ctrlKey, shiftKey: e.shiftKey, metaKey: e.metaKey }, location.origin);
  }
});

load();
