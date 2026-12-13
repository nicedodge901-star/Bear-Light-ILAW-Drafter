const API_BASE = location.port === '8000' ? '' : 'http://localhost:8000';

async function postJson(path, body, fallbackMsg) {
  let res;
  try {
    res = await fetch(`${API_BASE}${path}`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(body),
    });
  } catch {
    throw new Error('Cannot reach backend server. Ensure FastAPI is running at ' + (API_BASE || location.origin));
  }
  const data = await res.json().catch(() => ({}));
  if (!res.ok) {
    const err = new Error(data.error || fallbackMsg);
    err.status = res.status;
    if (data.retryAfter) err.retryAfter = Number(data.retryAfter); // 429: how many seconds the AI needs before the next request
    throw err;
  }
  return data;
}

export async function uploadAndExtractModule(file) {
  const formData = new FormData();
  formData.append('file', file);
  let res;
  try {
    res = await fetch(`${API_BASE}/api/extract-text`, { method: 'POST', body: formData });
  } catch {
    throw new Error('Cannot reach backend server to read the uploaded module.');
  }
  const data = await res.json().catch(() => ({}));
  if (!res.ok) throw new Error(data.error || 'Could not read the uploaded module file.');
  return data;
}

export const extractIntentions = (moduleText) =>
  postJson('/api/extract-intentions', { moduleText }, 'Failed to extract curriculum intentions from module.');

export const quickGenerate = (payload) =>
  postJson('/api/quick-generate', payload, 'Failed to generate ILAW lesson draft.');

// One request rewrites every chosen, unlocked section. Resolves to {draft, changed, skipped, check, usage}.
export const regenerate = (payload) => postJson('/api/regenerate', payload, 'Failed to regenerate the selected sections.');

// Deterministic structure check, no AI request. Safe to call after every edit.
export const checkDraft = (draft, moduleDigest) => postJson('/api/check-draft', { draft, moduleDigest }, 'Could not re-check the draft.');

export const reviewDraft = (draft) => postJson('/api/review-draft', { draft }, 'AI review failed.');

export async function getHealth() {
  try {
    const r = await fetch(`${API_BASE}/api/health`);
    return r.ok ? await r.json() : null;
  } catch {
    return null;
  }
}

export async function exportDocx(draft) {
  let res;
  try {
    res = await fetch(`${API_BASE}/api/export-docx`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(draft),
    });
  } catch {
    throw new Error('Cannot reach backend server for DOCX export.');
  }
  if (!res.ok) {
    const data = await res.json().catch(() => ({}));
    throw new Error(data.error || 'DOCX export failed.');
  }
  const blob = await res.blob();
  const disposition = res.headers.get('Content-Disposition') || '';
  const match = disposition.match(/filename="?([^";]+)"?/i);
  const filename = match?.[1] || 'Bear-Light-ILAW-Draft.docx';

  const url = URL.createObjectURL(blob);
  const a = document.createElement('a');
  a.href = url;
  a.download = filename;
  document.body.appendChild(a);
  a.click();
  a.remove();
  setTimeout(() => URL.revokeObjectURL(url), 1000);
}
