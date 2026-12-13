# Bear-Light (BlueDraft × ILAW Drafting Studio)

Draft a school **ILAW** lesson plan (`HEADER`, `Intentions.`, `Learning Experience.`, `Assessment.`, `Ways Forward`) with AI, **with or without a module**, then review, flag-check, edit and export it. Pure HTML/CSS/JS frontend + FastAPI backend.

## What it does
- **Generate with or without a module.** Upload `.pdf/.docx/.pptx/.txt/.md` (or paste text) to extract *verified verbatim* competencies, standards, objectives and references, or just type a topic.
- **Competencies are never invented.** With a module they are verbatim quotes. Without one, type them in the "Learning Competency & Objectives" box; if you leave it blank the draft shows a visible `[Isulat ang ...]` placeholder and the structure check **fails** until you replace it. Header fields you leave blank stay blank (reported as missing), never filled with made-up names.
- **In-text flags.** Anything the AI cannot ground in your inputs is highlighted in the text: assumptions, unverified details (numbers, names, dates), resources, class context, and claims the module does not cover. Per flag: **Accept**, **Edit**, **Fix with AI**, **Remove text**. Flags are checked by code (a flag whose quote is not in the text is dropped; a "from the module" claim whose module quote cannot be found becomes a flag).
- **Review and regenerate.** Every AI-writable section has **Regenerate**, **Suggest...** (your own instruction, e.g. "more hands-on"), **Lock/Unlock**, and **Undo** (version history, including your own edits). **Regenerate AI sections** rewrites all unlocked AI-drafted sections in ONE request and never touches sections you wrote, edited or locked.
- **Edit mode, Copy Window, AI Review (advisory), DOCX export, Print/PDF.** Export warns while flags or missing fields remain.
- **Autosave.** The draft and form are kept in the browser (a refresh never costs a request).

## Request budget (single model, no fallback ladder)
Exactly one provider is used (`ACTIVE_PROVIDER`, or the only key in `backend/.env`).
| Action | AI requests |
|---|---|
| Extract quotes from a module | 1 (reused afterwards; the module is not re-sent) |
| Generate a draft | 1 (+1 retry only if the reply is malformed) |
| Regenerate (one section, or many at once) | 1 |
| AI Review | 1 (button only) |
| Accepting/removing flags, editing, undo, lock, re-check, export | 0 |

On a rate limit (429) the app shows how long to wait, keeps your draft and inputs, and sends **no** request until the cooldown ends.

## Run locally
1. `pip install -r backend/requirements.txt` then copy `backend/.env.example` to `backend/.env` and set one API key.
2. From `backend/`: `uvicorn main:app --reload --port 8000`
3. Open `http://localhost:8000`
4. Tests (no API keys needed): `pip install pytest httpx` then `python -m pytest -q` in `backend/`.

## API
`POST /api/extract-intentions` · `/api/quick-generate` · `/api/generate-draft` · `/api/regenerate` · `/api/check-draft` (no AI) · `/api/review-draft` · `/api/extract-text` · `/api/export-docx` · `GET /api/health`
