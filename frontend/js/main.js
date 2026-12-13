import { $, esc, countWords, getPath } from './utils.js?v=20261212a';
import {
  uploadAndExtractModule,
  extractIntentions,
  quickGenerate,
  regenerate,
  checkDraft,
  reviewDraft,
  exportDocx,
  getHealth,
} from './api.js?v=20261212a';
import {
  renderIlawTemplate,
  renderComplianceBar,
  syncEditsIntoDraft,
  renderReviewBanner,
  draftToPlainText,
  aiPaths,
  countOpenFlags,
} from './preview.js?v=20261212a';

const SAVE_KEY = 'bearlight:session:v2';
const FORM_IDS = ['topicInput', 'lessonTitle', 'learningArea', 'teacherName', 'gradeSection', 'aiNotes', 'learnerContext', 'preLesson', 'formative', 'compEntry', 'stdEntry', 'objEntry'];

const state = {
  mode: 'weekly',
  sessions: '2',
  moduleText: '',
  moduleFileName: '',
  digest: null,
  draft: null,
  check: null,
  activeTab: 'template',
  copyFormat: 'plain',
  busy: false,
  cooldownUntil: 0,
};

/* ---------- small helpers ---------- */
const debounce = (fn, ms) => {
  let t;
  return (...a) => {
    clearTimeout(t);
    t = setTimeout(() => fn(...a), ms);
  };
};

function showError(msg) {
  const el = $('error-banner');
  el.textContent = msg || '';
  el.hidden = !msg;
}

let toastTimer;
function toast(msg, kind = 'info') {
  const el = $('toast');
  el.textContent = msg;
  el.className = `toast toast-${kind}`;
  el.hidden = false;
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => (el.hidden = true), kind === 'error' ? 7000 : 3500);
}

function setBusy(on, note = '') {
  state.busy = on;
  document.body.classList.toggle('busy', on);
  $('busy-note').hidden = !on;
  $('busy-note').textContent = note;
}

let cooldownTimer;
function startCooldown(seconds) {
  const s = Math.min(Math.max(Number(seconds) || 60, 5), 180);
  state.cooldownUntil = Date.now() + s * 1000;
  clearInterval(cooldownTimer);
  const tick = () => {
    const left = Math.ceil((state.cooldownUntil - Date.now()) / 1000);
    const btn = $('generate-btn');
    if (left <= 0) {
      clearInterval(cooldownTimer);
      $('busy-note').hidden = true;
      btn.disabled = false;
      $('generate-btn-text').textContent = 'Generate ILAW Draft';
      return;
    }
    btn.disabled = true;
    $('generate-btn-text').textContent = `AI limit reached · try again in ${left}s`;
    $('busy-note').hidden = false;
    $('busy-note').textContent = `Waiting for the AI limit to reset (${left}s). Your inputs and draft are safe.`;
  };
  tick();
  cooldownTimer = setInterval(tick, 1000);
}

function handleApiError(err) {
  showError(err.message);
  toast(err.message, 'error');
  if (err.retryAfter) startCooldown(err.retryAfter);
}

/** One AI request at a time, and none while the AI limit is cooling down (so no quota is wasted). */
function canSendRequest() {
  if (state.busy) return false;
  const left = Math.ceil((state.cooldownUntil - Date.now()) / 1000);
  if (left > 0) {
    toast(`Naghihintay pa sa limit ng AI. Subukan muli sa loob ng ${left} segundo.`, 'error');
    return false;
  }
  return true;
}

/* ---------- autosave (a refresh must never cost a request) ---------- */
function saveSession() {
  try {
    if (!state.draft && !FORM_IDS.some((id) => $(id).value.trim())) {
      localStorage.removeItem(SAVE_KEY);
      return;
    }
    const form = {};
    FORM_IDS.forEach((id) => (form[id] = $(id).value));
    localStorage.setItem(
      SAVE_KEY,
      JSON.stringify({ v: 2, savedAt: Date.now(), mode: state.mode, sessions: state.sessions, moduleFileName: state.moduleFileName, digest: state.digest, draft: state.draft, check: state.check, form }),
    );
  } catch {
    /* storage full or blocked: autosave is a convenience, never an error */
  }
}
const saveSoon = debounce(saveSession, 500);

function syncSegmentedButtons() {
  document.querySelectorAll('[data-mode]').forEach((b) => b.classList.toggle('active', b.dataset.mode === state.mode));
  document.querySelectorAll('[data-sessions]').forEach((b) => b.classList.toggle('active', b.dataset.sessions === state.sessions));
  $('modeBadge').textContent = state.mode === 'daily' ? 'Daily ILAW (D1–D5)' : 'Weekly ILAW';
}

function restoreSession() {
  let s;
  try {
    s = JSON.parse(localStorage.getItem(SAVE_KEY) || 'null');
  } catch {
    s = null;
  }
  if (!s || s.v !== 2) return;
  Object.entries(s.form || {}).forEach(([id, v]) => {
    if ($(id)) $(id).value = v;
  });
  state.mode = s.mode || 'weekly';
  state.sessions = s.sessions || '2';
  state.digest = s.digest || null;
  state.moduleFileName = s.moduleFileName || '';
  syncSegmentedButtons();
  if (state.digest) {
    $('dropzone').hidden = true;
    $('source-card').hidden = false;
    $('sourceFileName').textContent = state.moduleFileName || 'Module';
    $('sourceStats').textContent = 'Restored · verified quotes ready (re-upload the file only if you want to re-extract)';
    renderExtractedDigest(state.digest);
  }
  if (s.draft) {
    state.draft = s.draft;
    state.check = s.check || null;
    enableOutputControls(true);
    renderOutput();
    const when = new Date(s.savedAt).toLocaleString();
    $('restore-note').hidden = false;
    $('restore-note').innerHTML = `Nabawi ang huling draft mo (saved ${esc(when)}). <button type="button" id="discard-restore" class="text-link">Burahin at magsimula ulit</button>`;
    $('discard-restore').addEventListener('click', () => startNewDraft(true));
    recheck();
  }
}

/* ---------- provider status + stats ---------- */
async function refreshProviderHealth() {
  const h = await getHealth();
  if (!h?.providers) return;
  const active = h.active;
  $('provider-status').innerHTML = Object.entries(h.providers)
    .filter(([name, v]) => v.status !== 'unconfigured' && (!active || name === active))
    .map(([name, v]) => {
      const wait = v.cooldown_seconds ? ` · resets in ~${v.cooldown_seconds}s` : '';
      return `<span class="pchip" title="${esc(name)} (${esc(v.model || '')}): ${esc(v.status)}${wait}"><span class="dot dot-${esc(v.status)}"></span>${esc(name)}${wait ? ' · limit' : ''}</span>`;
    })
    .join('');
}

function updateStats() {
  const plain = draftToPlainText(state.draft);
  $('word-count').textContent = `${countWords(plain).toLocaleString()} words`;
  $('char-count').textContent = `${plain.length.toLocaleString()} characters`;
  $('grounding-mode').textContent = state.draft ? (state.draft?.meta?.hasModule ? 'Module-Grounded ILAW' : 'Topic-Generated ILAW') : 'Ready';
}

function refreshCopyWindow() {
  $('copy-textarea').value = !state.draft ? '' : state.copyFormat === 'json' ? JSON.stringify(state.draft, null, 2) : draftToPlainText(state.draft);
}

/* ---------- output rendering ---------- */
function renderOutput() {
  if (!state.draft) return;
  $('empty-state').hidden = true;
  $('docTitleDisplay').value = state.draft?.header?.lessonTitle?.text || '';
  if (state.activeTab === 'copy') {
    $('template-view').hidden = true;
    $('copy-view').hidden = false;
    refreshCopyWindow();
  } else {
    $('copy-view').hidden = true;
    $('template-view').hidden = false;
    renderIlawTemplate(state.draft, state.check, state.activeTab === 'edit');
  }
  updateStats();
  saveSoon();
}

let checkSeq = 0;
/** Deterministic re-check (no AI request). Updates only the status bar, so it never disturbs the cell being edited. */
async function recheck() {
  if (!state.draft) return;
  const mine = ++checkSeq;
  try {
    const check = await checkDraft(state.draft, state.digest);
    if (mine !== checkSeq) return; // a newer check is already on its way
    state.check = check;
    renderComplianceBar(state.check, state.draft);
    saveSoon();
  } catch {
    renderComplianceBar(state.check, state.draft); // offline: still refresh the live flag count
  }
}

function setActiveTab(tab) {
  if (state.activeTab === 'edit' && tab !== 'edit' && state.draft) {
    syncEditsIntoDraft(state.draft);
    recheck();
  }
  state.activeTab = tab;
  document.querySelectorAll('.tab-btn').forEach((btn) => {
    const on = btn.dataset.tab === tab;
    btn.classList.toggle('active', on);
    btn.setAttribute('aria-selected', on ? 'true' : 'false');
  });
  renderOutput();
}

function enableOutputControls(enabled) {
  ['ai-review-btn', 'regen-all-btn', 'quick-copy-btn', 'export-docx-btn', 'print-pdf-btn'].forEach((id) => ($(id).disabled = !enabled));
}

/* ---------- module digest ---------- */
function renderExtractedDigest(digest) {
  $('manual-intent').hidden = !!digest; // verified quotes replace typing the competency by hand
  if (!digest) {
    $('digest-box').hidden = true;
    return;
  }
  $('digest-box').hidden = false;
  $('digest-dropped').textContent = digest.dropped ? `${digest.dropped} unverified lines filtered` : '';
  const groups = [
    ['competencies', 'Learning Competencies'],
    ['standards', 'Curriculum Standards'],
    ['objectives', 'Learning Objectives'],
    ['references', 'References'],
  ];
  $('digest-groups').innerHTML =
    groups
      .map(([key, label]) => {
        const list = digest[key] || [];
        if (!list.length) return '';
        return `<div class="digest-group-title">${label}</div>${list
          .map((txt, i) => `<label class="digest-item"><input type="checkbox" data-dgroup="${key}" data-didx="${i}" checked /><span>${esc(txt)}</span></label>`)
          .join('')}`;
      })
      .join('') || '<p class="dropped-note">Walang competency o objective na nakita sa module. I-type ang mga ito sa ibaba, o subukan ang ibang file.</p>';
  if (!(digest.competencies || []).length && !(digest.objectives || []).length) $('manual-intent').hidden = false;
  if (digest.topic?.[0] && !$('lessonTitle').value.trim()) $('lessonTitle').value = digest.topic[0];
}

function readSelectedConfirmedFromDigest() {
  if (!state.digest) return null;
  const picked = { competencies: [], standards: [], objectives: [], references: [] };
  document.querySelectorAll('#digest-groups input[type="checkbox"]:checked').forEach((cb) => {
    const item = state.digest[cb.dataset.dgroup]?.[Number(cb.dataset.didx)];
    if (item) picked[cb.dataset.dgroup].push(item);
  });
  return wrapDaily(picked);
}

/** Competency/objectives the teacher typed by hand (no module). Never written by the AI. */
function readTypedConfirmed() {
  const lines = (id) => $(id).value.split('\n').map((s) => s.trim()).filter(Boolean);
  const typed = { competencies: lines('compEntry'), standards: lines('stdEntry'), objectives: lines('objEntry'), references: [] };
  return typed.competencies.length || typed.standards.length || typed.objectives.length ? wrapDaily(typed) : null;
}

function wrapDaily(c) {
  if (state.mode !== 'daily') return c;
  return { competencies: [c.competencies, [], [], [], []], standards: [c.standards, [], [], [], []], objectives: [c.objectives, [], [], [], []], references: c.references };
}

async function handleModuleTextLoaded(text, fileName) {
  state.moduleText = text;
  state.moduleFileName = fileName;
  state.digest = null;
  $('dropzone').hidden = true;
  $('paste-box').hidden = true;
  $('source-card').hidden = false;
  $('sourceFileName').textContent = fileName;
  $('sourceStats').textContent = `${countWords(text).toLocaleString()} words · Extracting curriculum quotes...`;
  if (!canSendRequest()) {
    $('sourceStats').textContent = `${countWords(text).toLocaleString()} words · Ready. Quotes will be extracted when the AI limit resets.`;
    return;
  }
  setBusy(true, 'Reading the module...');
  try {
    const digest = await extractIntentions(text);
    state.digest = digest;
    $('sourceStats').textContent = `${countWords(text).toLocaleString()} words · Verified quotes extracted`;
    renderExtractedDigest(digest);
    saveSoon();
  } catch (err) {
    $('sourceStats').textContent = `${countWords(text).toLocaleString()} words · ${err.message}`;
    if (err.retryAfter) startCooldown(err.retryAfter);
  } finally {
    setBusy(false);
  }
}

async function handleFileSelected(file) {
  if (!file) return;
  showError('');
  try {
    $('source-card').hidden = false;
    $('dropzone').hidden = true;
    $('sourceFileName').textContent = file.name;
    $('sourceStats').textContent = 'Reading file on server...';
    const res = await uploadAndExtractModule(file);
    await handleModuleTextLoaded(res.textContent, res.name || file.name);
  } catch (err) {
    showError(err.message);
    clearSource();
  }
}

function clearSource() {
  state.moduleText = '';
  state.moduleFileName = '';
  state.digest = null;
  $('moduleFile').value = '';
  $('pasteModuleText').value = '';
  $('source-card').hidden = true;
  $('digest-box').hidden = true;
  $('dropzone').hidden = false;
  $('manual-intent').hidden = false;
  saveSoon();
}

/* ---------- left panel wiring ---------- */
document.querySelectorAll('[data-sample]').forEach((btn) => btn.addEventListener('click', () => ($('topicInput').value = btn.dataset.sample)));

document.querySelectorAll('[data-mode]').forEach((btn) =>
  btn.addEventListener('click', () => {
    state.mode = btn.dataset.mode;
    syncSegmentedButtons();
    saveSoon();
  }),
);

document.querySelectorAll('[data-sessions]').forEach((btn) =>
  btn.addEventListener('click', () => {
    state.sessions = btn.dataset.sessions;
    syncSegmentedButtons();
    saveSoon();
  }),
);

$('browse-btn').addEventListener('click', () => $('moduleFile').click());
$('moduleFile').addEventListener('change', (e) => handleFileSelected(e.target.files?.[0]));

const dz = $('dropzone');
dz.addEventListener('dragover', (e) => {
  e.preventDefault();
  dz.classList.add('dragover');
});
dz.addEventListener('dragleave', () => dz.classList.remove('dragover'));
dz.addEventListener('drop', (e) => {
  e.preventDefault();
  dz.classList.remove('dragover');
  handleFileSelected(e.dataTransfer.files?.[0]);
});

$('toggle-paste-btn').addEventListener('click', () => {
  const pb = $('paste-box');
  pb.hidden = !pb.hidden;
  dz.hidden = !pb.hidden;
});

$('pasteModuleText').addEventListener('blur', () => {
  const val = $('pasteModuleText').value.trim();
  if (val.length >= 200 && val !== state.moduleText) handleModuleTextLoaded(val, 'Pasted Module Text');
});

$('clear-source-btn').addEventListener('click', clearSource);
$('draft-form').addEventListener('input', saveSoon);

/* ---------- tabs / nav ---------- */
document.querySelectorAll('.tab-btn').forEach((btn) => btn.addEventListener('click', () => setActiveTab(btn.dataset.tab)));

document.querySelectorAll('[data-copyfmt]').forEach((btn) =>
  btn.addEventListener('click', () => {
    state.copyFormat = btn.dataset.copyfmt;
    document.querySelectorAll('[data-copyfmt]').forEach((b) => b.classList.toggle('active', b === btn));
    refreshCopyWindow();
  }),
);

document.querySelectorAll('[data-nav]').forEach((btn) =>
  btn.addEventListener('click', () => {
    const t = btn.dataset.nav;
    if (t === 'input') $('topicInput').focus();
    else setActiveTab(t);
  }),
);

/* ---------- generate ---------- */
$('draft-form').addEventListener('submit', async (e) => {
  e.preventDefault();
  showError('');
  const topic = $('topicInput').value.trim();
  const lessonTitle = $('lessonTitle').value.trim() || topic;
  const effectiveModuleText = state.moduleText || $('pasteModuleText').value.trim();

  if (!topic && !lessonTitle && !effectiveModuleText && !state.digest) {
    showError('Maglagay ng paksa/lesson title o mag-upload ng module muna.');
    return;
  }
  if (state.draft && !confirm('May draft na sa kanan. Papalitan ito ng bagong gagawin ng AI (mawawala ang mga ine-edit mo). Magpatuloy?')) return;
  if (!canSendRequest()) return;

  const btn = $('generate-btn');
  btn.disabled = true;
  $('generate-btn-text').textContent = effectiveModuleText || state.digest ? 'Reading module & drafting ILAW template...' : 'Generating ILAW draft...';
  setBusy(true, 'Isinusulat ng AI ang draft (1 request)...');

  try {
    const payload = {
      header: {
        lessonTitle,
        learningArea: $('learningArea').value.trim(),
        teacherName: $('teacherName').value.trim(),
        gradeSection: $('gradeSection').value.trim(),
        noOfSessions: state.sessions,
      },
      mode: state.mode,
      topic: topic || lessonTitle,
      notes: $('aiNotes').value.trim(),
      moduleText: state.digest ? '' : effectiveModuleText, // the verified digest is reused: the module is never re-sent
      moduleDigest: state.digest,
      confirmed: state.digest ? readSelectedConfirmedFromDigest() : readTypedConfirmed(),
      answers: { learnerContext: $('learnerContext').value.trim(), preLesson: $('preLesson').value.trim(), formative: $('formative').value.trim() },
    };
    const res = await quickGenerate(payload);
    state.draft = res.draft;
    state.check = res.check;
    if (res.digest && !state.digest) {
      state.digest = res.digest;
      renderExtractedDigest(res.digest);
    }
    $('review-bar').innerHTML = '';
    $('restore-note').hidden = true;
    enableOutputControls(true);
    state.activeTab = 'template';
    document.querySelectorAll('.tab-btn').forEach((b) => b.classList.toggle('active', b.dataset.tab === 'template'));
    renderOutput();
    saveSession();
    const open = countOpenFlags(state.draft);
    toast(open ? `Handa na ang draft. ${open} bahagi ang kailangan mong suriin (naka-highlight).` : 'Handa na ang draft.');
  } catch (err) {
    handleApiError(err);
  } finally {
    setBusy(false);
    if (Date.now() >= state.cooldownUntil) {
      btn.disabled = false;
      $('generate-btn-text').textContent = 'Generate ILAW Draft';
    }
    refreshProviderHealth();
  }
});

$('load-blank-template-btn').addEventListener('click', () => {
  const n = Number(state.sessions) || 2;
  const leaf = (src = 'teacher') => ({ text: '', source: src, locked: false, flags: [], versions: [] });
  state.draft = {
    mode: state.mode,
    header: { lessonTitle: leaf(), learningArea: leaf(), teacherName: leaf(), gradeSection: leaf(), noOfSessions: { text: String(n), source: 'teacher' }, references: leaf() },
    intentions: { competencies: leaf('teacher-edited'), standards: leaf('teacher-edited'), objectives: leaf('teacher-edited'), learnerContext: leaf() },
    experience: { preLesson: leaf(), flow: Array.from({ length: n }, () => leaf()), learningResources: leaf(), integration: leaf() },
    assessment: { formative: leaf() },
    waysForward: { extendedLearning: leaf(), reflections: leaf() },
    meta: { hasModule: false },
  };
  state.check = null;
  enableOutputControls(true);
  setActiveTab('edit');
  recheck();
});

/* ---------- review: flags, regenerate, suggestions, lock, undo ---------- */
function leafAt(path) {
  return getPath(state.draft, path);
}

function afterDraftChange() {
  renderOutput();
  recheck();
}

async function runRegenerate(paths, suggestion = '') {
  if (!state.draft || !paths.length || !canSendRequest()) return;
  if (state.activeTab === 'edit') syncEditsIntoDraft(state.draft);
  const edited = paths.filter((p) => {
    const l = leafAt(p);
    return l && String(l.text || '').trim() && l.source !== 'ai-drafted' && !l.locked;
  });
  if (edited.length && !confirm(`${edited.length} sa napili ay isinulat o ine-edit mo. Papalitan ito ng AI. Maibabalik mo ito gamit ang Undo. Magpatuloy?`)) return;

  setBusy(true, paths.length === 1 ? 'Nire-regenerate ang bahaging ito (1 request)...' : `Nire-regenerate ang ${paths.length} bahagi (1 request)...`);
  try {
    const res = await regenerate({
      draft: state.draft,
      targets: paths,
      suggestion,
      moduleDigest: state.digest,
      topic: $('topicInput').value.trim(),
      notes: $('aiNotes').value.trim(),
    });
    state.draft = res.draft;
    state.check = res.check;
    renderOutput();
    toast(res.skipped?.length ? `Na-regenerate: ${res.changed.length}. Nilaktawan ang ${res.skipped.length} na naka-lock.` : `Na-regenerate: ${res.changed.length} bahagi. May Undo kung ayaw mo.`);
    refreshProviderHealth();
  } catch (err) {
    handleApiError(err); // the draft on screen is untouched
  } finally {
    setBusy(false);
  }
}

function undoLeaf(path) {
  const leaf = leafAt(path);
  if (!leaf) return;
  leaf.versions = leaf.versions || [];
  let i = leaf.versions.map((v) => v.text).lastIndexOf(leaf.text);
  if (i === -1 && String(leaf.text || '').trim()) {
    leaf.versions.push({ text: leaf.text, source: 'teacher-edited', ts: new Date().toISOString(), flags: JSON.parse(JSON.stringify(leaf.flags || [])) });
    i = leaf.versions.length - 1;
  }
  const prev = i === -1 ? leaf.versions[leaf.versions.length - 1] : leaf.versions[i - 1];
  if (!prev) return;
  leaf.text = prev.text;
  leaf.source = prev.source || 'teacher-edited';
  leaf.flags = JSON.parse(JSON.stringify(prev.flags || []));
}

function openSuggestBox(path, prefill = '') {
  const box = document.querySelector(`[data-tools="${path}"] .suggest-box`);
  if (!box) return;
  box.hidden = false;
  const ta = box.querySelector('textarea');
  if (prefill) ta.value = prefill;
  ta.focus();
}

const sheetClick = async (e) => {
  const btn = e.target.closest('[data-action]');
  if (!btn || !state.draft) return;
  const action = btn.dataset.action;
  const flagLi = btn.closest('.flagitem');
  const path = btn.dataset.leaf || flagLi?.dataset.leaf;
  if (state.busy) return;
  if (state.activeTab === 'edit') syncEditsIntoDraft(state.draft); // never lose what was just typed

  if (action === 'regen') return runRegenerate([path]);
  if (action === 'suggest') return openSuggestBox(path);
  if (action === 'suggest-go') {
    const text = btn.closest('.suggest-box').querySelector('textarea').value.trim();
    if (!text) return toast('Isulat muna ang suhestiyon mo (o pindutin ang Regenerate para walang suhestiyon).', 'error');
    return runRegenerate([path], text);
  }
  if (action === 'lock') {
    const leaf = leafAt(path);
    leaf.locked = !leaf.locked;
    return afterDraftChange();
  }
  if (action === 'undo') {
    undoLeaf(path);
    return afterDraftChange();
  }

  const leaf = path ? leafAt(path) : null;
  const flag = leaf?.flags?.find((f) => f.id === flagLi?.dataset.flag);
  if (!flag) return;
  if (action === 'flag-accept') {
    flag.status = 'accepted';
    return afterDraftChange();
  }
  if (action === 'flag-remove') {
    leaf.text = leaf.text.replace(flag.quote, '').replace(/ {2,}/g, ' ').replace(/\s+([,.;:!?])/g, '$1').trim();
    flag.status = 'removed';
    if (leaf.source === 'ai-drafted') leaf.source = 'teacher-edited';
    return afterDraftChange();
  }
  if (action === 'flag-fix') return openSuggestBox(path, `Palitan o alisin ang "${flag.quote}"${flag.note ? ` (${flag.note})` : ''}. Gumamit lang ng detalyeng nasa module o sa input ko.`);
  if (action === 'flag-edit') {
    if (state.activeTab !== 'edit') setActiveTab('edit');
    const mark = document.querySelector(`#ilaw-sheet mark[data-flag="${flag.id}"]`);
    mark?.scrollIntoView({ block: 'center', behavior: 'smooth' });
    const cell = mark?.closest('.cell');
    cell?.focus();
  }
};
$('ilaw-sheet').addEventListener('click', sheetClick);

$('ilaw-sheet').addEventListener(
  'input',
  debounce(() => {
    if (state.activeTab !== 'edit' || !state.draft) return;
    syncEditsIntoDraft(state.draft);
    recheck();
    saveSoon();
  }, 700),
);

$('regen-all-btn').addEventListener('click', () => {
  if (!state.draft) return;
  if (state.activeTab === 'edit') syncEditsIntoDraft(state.draft);
  // only sections still in the AI's own words: anything the teacher wrote or edited is left alone
  const paths = aiPaths(state.draft).filter((p) => {
    const l = leafAt(p);
    return l && l.source === 'ai-drafted' && !l.locked;
  });
  if (!paths.length) return toast('Walang AI-drafted na bahaging puwedeng i-regenerate (lahat ay naka-lock o ine-edit mo na).', 'error');
  if (!confirm(`I-regenerate ang ${paths.length} AI-drafted na bahagi sa isang request? Hindi gagalawin ang mga naka-lock at ang isinulat o ine-edit mo.`)) return;
  runRegenerate(paths);
});

/* ---------- output toolbar ---------- */
$('quick-copy-btn').addEventListener('click', async () => {
  if (!state.draft) return;
  if (state.activeTab === 'edit') syncEditsIntoDraft(state.draft);
  await navigator.clipboard.writeText(draftToPlainText(state.draft));
  const btn = $('quick-copy-btn');
  btn.textContent = 'Copied!';
  setTimeout(() => (btn.textContent = 'Copy'), 1500);
});

$('copy-window-btn').addEventListener('click', async () => {
  await navigator.clipboard.writeText($('copy-textarea').value);
  const btn = $('copy-window-btn');
  btn.textContent = 'Copied to Clipboard';
  setTimeout(() => (btn.textContent = 'Copy All Text'), 1500);
});

$('select-all-btn').addEventListener('click', () => {
  $('copy-textarea').focus();
  $('copy-textarea').select();
});

$('export-docx-btn').addEventListener('click', async () => {
  if (!state.draft) return;
  if (state.activeTab === 'edit') syncEditsIntoDraft(state.draft);
  try {
    state.check = await checkDraft(state.draft, state.digest);
  } catch {
    /* export anyway: the check is advisory */
  }
  const open = countOpenFlags(state.draft);
  const fail = state.check?.fail || 0;
  if ((open || fail) && !confirm(`${open ? `May ${open} bukas na flag. ` : ''}${fail ? `May ${fail} kulang na kailangang field. ` : ''}I-export pa rin ang DOCX? (Mas mainam na suriin muna.)`)) {
    renderOutput();
    return;
  }
  const btn = $('export-docx-btn');
  btn.disabled = true;
  btn.textContent = 'Exporting...';
  try {
    await exportDocx(state.draft);
  } catch (err) {
    handleApiError(err);
  } finally {
    btn.disabled = false;
    btn.textContent = 'Export DOCX';
  }
});

$('print-pdf-btn').addEventListener('click', () => {
  if (state.activeTab === 'edit' && state.draft) syncEditsIntoDraft(state.draft);
  if (state.activeTab === 'copy') setActiveTab('template');
  window.print();
});

$('ai-review-btn').addEventListener('click', async () => {
  if (!state.draft || !canSendRequest()) return;
  if (state.activeTab === 'edit') syncEditsIntoDraft(state.draft);
  const btn = $('ai-review-btn');
  btn.textContent = 'Reviewing...';
  setBusy(true, 'Sinusuri ng AI ang draft (1 request)...');
  try {
    const rev = await reviewDraft(state.draft);
    if (state.activeTab === 'copy') setActiveTab('template');
    else renderOutput();
    renderReviewBanner(rev);
  } catch (err) {
    handleApiError(err);
  } finally {
    setBusy(false);
    btn.textContent = 'AI Review';
  }
});

function startNewDraft(skipConfirm = false) {
  if (!skipConfirm && state.draft && !confirm('Magsisimula ng bagong draft. Mawawala ang kasalukuyang draft. Magpatuloy?')) return;
  clearSource();
  FORM_IDS.forEach((id) => ($(id).value = ''));
  state.draft = null;
  state.check = null;
  $('template-view').hidden = true;
  $('copy-view').hidden = true;
  $('empty-state').hidden = false;
  $('restore-note').hidden = true;
  $('review-bar').innerHTML = '';
  renderComplianceBar(null, null);
  enableOutputControls(false);
  showError('');
  updateStats();
  try {
    localStorage.removeItem(SAVE_KEY);
  } catch {
    /* ignore */
  }
}
$('new-draft-btn').addEventListener('click', () => startNewDraft());

enableOutputControls(false);
restoreSession();
refreshProviderHealth();
