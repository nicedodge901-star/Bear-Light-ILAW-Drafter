import { $, esc, getPath, setPath } from './utils.js?v=20261212a';

export const NEEDS_INPUT = '[Isulat ang '; // must match backend/pipeline.py: a visible placeholder, never an invented competency

const SRC_LABEL = {
  extracted: 'From module',
  teacher: 'Teacher input',
  'ai-organized': 'AI organized',
  'ai-drafted': 'AI drafted',
  unverified: 'Typed / unverified',
  'teacher-edited': 'Edited',
};

const KIND_LABEL = {
  assumption: 'AI assumption',
  'unverified-fact': 'Unverified detail',
  resource: 'Suggested resource',
  'class-context': 'Class context',
  'not-in-module': 'Not in module',
};

const STATUS_LABEL = {
  pass: 'Structure Complete',
  review: 'Needs Review',
  fail: 'Missing Required Fields',
};

/** Every leaf the AI is allowed to (re)write. Header, locked intentions, Learner Context and Reflections are never in this list. */
export const aiPaths = (draft) => [
  'experience.preLesson',
  ...(draft?.experience?.flow || []).map((_, i) => `experience.flow.${i}`),
  'experience.learningResources',
  'experience.integration',
  'assessment.formative',
  'waysForward.extendedLearning',
];

export function allLeaves(draft) {
  const out = [];
  for (const sec of Object.values(draft || {})) {
    if (!sec || typeof sec !== 'object') continue;
    for (const v of Object.values(sec)) for (const leaf of Array.isArray(v) ? v : [v]) if (leaf && typeof leaf === 'object' && 'text' in leaf) out.push(leaf);
  }
  return out;
}

export const countOpenFlags = (draft) =>
  allLeaves(draft).reduce((n, leaf) => n + (leaf.flags || []).filter((f) => f.status === 'open').length, 0);

/** Text with every open flag's quote wrapped in <mark>. Quotes are matched by exact text, so an edited quote simply stops highlighting. */
function highlight(text, flags) {
  const t = String(text ?? '');
  const spans = (flags || [])
    .filter((f) => f.status === 'open' && f.quote && t.includes(f.quote))
    .map((f) => ({ s: t.indexOf(f.quote), e: t.indexOf(f.quote) + f.quote.length, f }))
    .sort((a, b) => a.s - b.s);
  let out = '';
  let pos = 0;
  for (const { s, e, f } of spans) {
    if (s < pos) continue; // overlapping quotes: the first one wins
    const tip = `${KIND_LABEL[f.kind] || f.kind}${f.note ? ': ' + f.note : ''}`;
    out += `${esc(t.slice(pos, s))}<mark class="flag flag-${esc(f.kind)}" data-flag="${esc(f.id)}" title="${esc(tip)}">${esc(t.slice(s, e))}</mark>`;
    pos = e;
  }
  return out + esc(t.slice(pos));
}

function renderFlags(path, leaf) {
  const open = (leaf?.flags || []).filter((f) => f.status === 'open');
  if (!open.length && !leaf?.flagsCapped) return '';
  const items = open
    .map(
      (f) => `<li class="flagitem" data-flag="${esc(f.id)}" data-leaf="${esc(path)}">
        <span class="fk fk-${esc(f.kind)}">${esc(KIND_LABEL[f.kind] || f.kind)}</span>
        <span class="fq">&ldquo;${esc(f.quote)}&rdquo;</span>${f.note ? `<span class="fn"> &mdash; ${esc(f.note)}</span>` : ''}
        <span class="fact">
          <button type="button" class="flag-act" data-action="flag-accept">Accept</button>
          <button type="button" class="flag-act" data-action="flag-edit">Edit</button>
          <button type="button" class="flag-act" data-action="flag-fix">Fix with AI</button>
          <button type="button" class="flag-act danger" data-action="flag-remove">Remove text</button>
        </span>
      </li>`,
    )
    .join('');
  const more = leaf.flagsCapped ? `<li class="flagmore">+${leaf.flagsCapped} more flagged parts were merged or hidden. Review this section carefully.</li>` : '';
  return `<ul class="flagnotes no-print">${items}${more}</ul>`;
}

function renderTag(leaf) {
  if (!leaf || !leaf.source) return '';
  const lock = leaf.locked ? '<span class="lockbadge no-print" title="Hindi ito ire-regenerate ng AI">Locked</span>' : '';
  return `<span class="src src-${esc(leaf.source)} no-print">${esc(SRC_LABEL[leaf.source] || leaf.source)}</span>${lock}`;
}

function canUndo(leaf) {
  const vs = leaf?.versions || [];
  const i = vs.map((v) => v.text).lastIndexOf(leaf?.text);
  return i === -1 ? vs.length > 0 : i > 0;
}

function sectionTools(path, leaf) {
  const blank = !String(leaf?.text || '').trim();
  return `<div class="tools no-print" data-tools="${esc(path)}">
    <button type="button" class="tbtn" data-action="regen" data-leaf="${esc(path)}">${blank ? 'Generate' : 'Regenerate'}</button>
    <button type="button" class="tbtn" data-action="suggest" data-leaf="${esc(path)}">Suggest&hellip;</button>
    <button type="button" class="tbtn" data-action="lock" data-leaf="${esc(path)}" aria-pressed="${leaf?.locked ? 'true' : 'false'}">${leaf?.locked ? 'Unlock' : 'Lock'}</button>
    <button type="button" class="tbtn" data-action="undo" data-leaf="${esc(path)}" ${canUndo(leaf) ? '' : 'disabled'}>Undo</button>
    <div class="suggest-box" hidden>
      <textarea rows="2" maxlength="1500" placeholder="Halimbawa: gawing mas hands-on, may pangkatang gawain, mas maikli, gamitin ang halimbawa mula sa module..."></textarea>
      <button type="button" class="tbtn primary" data-action="suggest-go" data-leaf="${esc(path)}">Regenerate with this</button>
    </div>
  </div>`;
}

/** An AI-writable / teacher-writable leaf: highlighted text, source tag, flag list and the section toolbar. */
function leafBlock(draft, path, isEditing, { tools = false } = {}) {
  const leaf = getPath(draft, path) || {};
  const pending = String(leaf.text || '').startsWith(NEEDS_INPUT) ? ' pending' : '';
  return `<span class="cell${pending}" data-path="${path}.text" contenteditable="${isEditing ? 'true' : 'false'}">${highlight(leaf.text, leaf.flags)}</span>${renderTag(leaf)}${renderFlags(path, leaf)}${tools ? sectionTools(path, leaf) : ''}`;
}

function dayTable(days, path, editable) {
  return `<table class="days">
    <tr>${[1, 2, 3, 4, 5].map((i) => `<th>Day ${i}</th>`).join('')}</tr>
    <tr>${[0, 1, 2, 3, 4]
      .map((i) => `<td><span class="cell${String(days[i] || '').startsWith(NEEDS_INPUT) ? ' pending' : ''}" ${editable ? `data-path="${path}.days.${i}" contenteditable="true"` : ''}>${esc(days[i] || '')}</span></td>`)
      .join('')}</tr>
  </table>`;
}

/** Competency / standards / objectives. Verbatim module quotes stay read-only; typed (unverified) ones are editable in Edit mode. */
function intentCell(draft, label, path, isEditing) {
  const leaf = getPath(draft, path) || {};
  const editable = isEditing && leaf.source !== 'extracted';
  const head = label ? `<div class="sub"><strong>${label}</strong></div>` : '';
  const pending = String(leaf.text || '').startsWith(NEEDS_INPUT) ? ' pending' : '';
  const body = leaf.days
    ? dayTable(leaf.days, path, editable)
    : `<span class="cell${pending}" ${editable ? `data-path="${path}.text" contenteditable="true"` : ''}>${esc(leaf.text)}</span>`;
  return head + body + renderTag(leaf);
}

const row = (label, inner) => `<tr><th>${label}</th><td>${inner}</td></tr>`;

export function renderIlawTemplate(draft, check, isEditing = false) {
  const flow = getPath(draft, 'experience.flow') || [];
  const flowHtml = flow.length
    ? flow.map((_, i) => `<div class="sess"><strong>Sesyon ${i + 1}</strong><br>${leafBlock(draft, `experience.flow.${i}`, isEditing, { tools: true })}</div>`).join('')
    : '<span class="cell"></span>';
  const head = (path) => leafBlock(draft, path, isEditing);
  const body = (path) => leafBlock(draft, path, isEditing, { tools: true });

  $('ilaw-sheet').innerHTML = `
    <h3>HEADER</h3>
    <table>
      ${row('Lesson Title', head('header.lessonTitle'))}
      ${row('Learning Area/s', head('header.learningArea'))}
      ${row('Name of Teacher/s', head('header.teacherName'))}
      ${row('Grade Level and Section', head('header.gradeSection'))}
      ${row('No. of Sessions', head('header.noOfSessions'))}
      ${row('References <small>(books, websites, toolkits, etc.)</small>', head('header.references'))}
    </table>

    <table>
      <tr><th class="band" colspan="2">Intentions.</th></tr>
      ${row(
        'Learning Competency and Curriculum Standards:',
        intentCell(draft, 'Learning Competency', 'intentions.competencies', isEditing) + intentCell(draft, 'Curriculum Standards', 'intentions.standards', isEditing),
      )}
      ${row('Learning Objectives:', intentCell(draft, '', 'intentions.objectives', isEditing))}
      ${row('Learner Context:', head('intentions.learnerContext'))}
    </table>

    <table>
      <tr><th class="band" colspan="2">Learning Experience.</th></tr>
      ${row('Pre-Lesson:', body('experience.preLesson'))}
      ${row('Flow:', flowHtml)}
      ${row('Learning Resources:', body('experience.learningResources'))}
      ${row('Opportunities for integration:', body('experience.integration'))}
    </table>

    <table>
      <tr><th class="band" colspan="2">Assessment.</th></tr>
      ${row('Formative Assessment:', body('assessment.formative'))}
    </table>

    <table>
      <tr><th class="band" colspan="2">Ways Forward</th></tr>
      ${row('Extended learning opportunities:', body('waysForward.extendedLearning'))}
      ${row('Reflections:', head('waysForward.reflections'))}
    </table>

    <p class="prepared"><strong>Prepared by:</strong> ${esc(getPath(draft, 'header.teacherName')?.text)}</p>
    <p class="disclaimer no-print">Draft generated via Bear-Light × BlueDraft ILAW Template. Review and verify before official school submission.</p>
  `;
  renderComplianceBar(check, draft);
}

/** Structure check + no-module notice + the live open-flag count. Cheap to call: it never touches the editable cells. */
export function renderComplianceBar(check, draft) {
  const bar = $('compliance-bar');
  const pill = $('status-indicator');
  if (!draft) {
    bar.innerHTML = '';
    pill.hidden = true;
    return;
  }
  const open = countOpenFlags(draft);
  const hasAi = allLeaves(draft).some((l) => l.source === 'ai-drafted' || (l.versions || []).some((v) => v.source === 'ai-drafted'));
  const notice =
    !draft.meta?.hasModule && hasAi
      ? '<div class="notice">Walang module: ang nilalaman ay mula sa pangkalahatang kaalaman ng AI, hindi sa module mo. Suriin ang bawat bahagi bago gamitin.</div>'
      : '';
  let main = '';
  if (check) {
    const items = (check.flags || []).map((f) => `<li><strong>${esc(f.field)}:</strong> ${esc(f.message)}</li>`).join('');
    main = `
      <div>
        <strong>Structure Check:</strong>
        <span class="comp-badge comp-${esc(check.status)}">${STATUS_LABEL[check.status] || check.status}</span>
        <span> (${check.fail} missing · ${check.warn} review · ${open} open flag${open === 1 ? '' : 's'})</span>
      </div>
      ${items ? `<ul>${items}</ul>` : ''}`;
  }
  bar.innerHTML = notice || main ? `<div class="compliance">${notice}${main}</div>` : '';

  if (check) {
    pill.hidden = false;
    pill.className = `status-pill comp-badge comp-${check.status}`;
    pill.textContent = `${STATUS_LABEL[check.status] || check.status}${open ? ` · ${open} flag${open === 1 ? '' : 's'}` : ''}`;
  } else pill.hidden = true;
}

/** Copy what the teacher typed in the editable cells back into the draft. Flags whose quote no longer exists become 'stale'. */
export function syncEditsIntoDraft(draft) {
  document.querySelectorAll('#ilaw-sheet [data-path][contenteditable="true"]').forEach  /* only real editable cells: never buttons */((el) => {
    const text = (el.innerText ?? el.textContent).replace(/\u00a0/g, ' ').trim();
    setPath(draft, el.dataset.path, text);
    const leaf = getPath(draft, el.dataset.path.replace(/\.text$/, ''));
    if (!leaf || typeof leaf !== 'object') return;
    for (const f of leaf.flags || []) if (f.status === 'open' && !text.includes(f.quote)) f.status = 'stale';
    const sameAsAi = (leaf.versions || []).some((v) => v.source === 'ai-drafted' && v.text === text);
    if (leaf.source === 'ai-drafted' && !sameAsAi) leaf.source = 'teacher-edited';
  });
}

export function renderReviewBanner(review) {
  const items = (review.flags || [])
    .map((f) => `<li><strong>[${esc(f.level.toUpperCase())}] ${esc(f.field)}:</strong> ${esc(f.message)}${f.quote ? ` <em>("${esc(f.quote)}")</em>` : ''}</li>`)
    .join('');
  $('review-bar').innerHTML = `
    <div class="compliance">
      <div><strong>Advisory AI Review:</strong> ${esc(review.verdict)} (${review.fail} critical · ${review.warn} warnings)</div>
      ${items ? `<ul>${items}</ul>` : '<p style="margin:6px 0 0;">No major issues flagged.</p>'}
    </div>
  `;
}

export function draftToPlainText(d) {
  if (!d) return '';
  const t = (p) => getPath(d, p)?.text || '';
  const days = (p) => (getPath(d, p)?.days || []).map((x, i) => `Day ${i + 1}: ${x}`).join('\n');
  const lock = (p) => (getPath(d, p)?.days ? days(p) : t(p));
  const flow = (getPath(d, 'experience.flow') || []).map((f, i) => `Sesyon ${i + 1}: ${f.text}`).join('\n');

  return [
    'HEADER',
    `Lesson Title: ${t('header.lessonTitle')}`,
    `Learning Area/s: ${t('header.learningArea')}`,
    `Name of Teacher/s: ${t('header.teacherName')}`,
    `Grade Level and Section: ${t('header.gradeSection')}`,
    `No. of Sessions: ${t('header.noOfSessions')}`,
    `References: ${t('header.references')}`,
    '',
    'Intentions.',
    `Learning Competency:\n${lock('intentions.competencies')}`,
    `Curriculum Standards:\n${lock('intentions.standards')}`,
    `Learning Objectives:\n${lock('intentions.objectives')}`,
    `Learner Context: ${t('intentions.learnerContext')}`,
    '',
    'Learning Experience.',
    `Pre-Lesson: ${t('experience.preLesson')}`,
    `Flow:\n${flow}`,
    `Learning Resources: ${t('experience.learningResources')}`,
    `Opportunities for integration: ${t('experience.integration')}`,
    '',
    'Assessment.',
    `Formative Assessment: ${t('assessment.formative')}`,
    '',
    'Ways Forward',
    `Extended learning opportunities: ${t('waysForward.extendedLearning')}`,
    `Reflections: ${t('waysForward.reflections')}`,
    '',
    `Prepared by: ${t('header.teacherName')}`,
  ].join('\n');
}
