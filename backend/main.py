"""Bear-Light backend. Run: uvicorn main:app --reload --port 8000  (from backend/)
Serves the API and the static frontend, so http://localhost:8000 is the whole app."""
import json, logging, os, re, time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from io import BytesIO
from pathlib import Path

from dotenv import load_dotenv
from fastapi import FastAPI, File, UploadFile
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse, Response
from fastapi.staticfiles import StaticFiles
from openai import OpenAI
from pydantic import BaseModel, Field

import pipeline

load_dotenv(Path(__file__).resolve().parent / ".env")  # always backend/.env, whatever folder uvicorn starts from
log = logging.getLogger("bear-light"); logging.basicConfig(level=logging.INFO)
app = FastAPI()


@app.middleware("http")
async def no_cache_for_the_frontend(request, call_next):
    """Browsers keep old CSS/JS for days (heuristic caching), which shows a broken mix of old and new files after an update. no-cache = always re-check."""
    resp = await call_next(request)
    if not request.url.path.startswith("/api"): resp.headers["Cache-Control"] = "no-cache"
    return resp

ORIGINS = [o.strip() for o in os.getenv("ALLOWED_ORIGINS", "http://localhost:8000,http://127.0.0.1:8000,http://localhost:5500,http://127.0.0.1:5500").split(",") if o.strip()]
app.add_middleware(CORSMiddleware, allow_origins=["*"], allow_methods=["*"], allow_headers=["*"])

# ---------- providers ----------
OPENAI_COMPAT = {  # name: (base_url, key env, model env, default model). Defaults are overridden by backend/.env
    "mistral": ("https://api.mistral.ai/v1", "MISTRAL_API_KEY", "MISTRAL_MODEL", "mistral-small-latest"),
    "groq": ("https://api.groq.com/openai/v1", "GROQ_API_KEY", "GROQ_MODEL", "openai/gpt-oss-120b"),
    "cloudflare": ("https://api.cloudflare.com/client/v4/accounts/{ACCOUNT}/ai/v1", "CLOUDFLARE_API_TOKEN", "CLOUDFLARE_MODEL", "@cf/openai/gpt-oss-120b"),
    "failsafe": ("https://openrouter.ai/api/v1", "OPENROUTER_API_KEY", "FAILSAFE_MODEL", ""),  # PAID model via your OpenRouter credit; off unless FAILSAFE_MODEL is set
    "openrouter": ("https://openrouter.ai/api/v1", "OPENROUTER_API_KEY", "OPENROUTER_MODEL", "meta-llama/llama-3.3-70b-instruct:free"),
}
GEMINI_DEFAULT_MODEL = "gemini-3.6-flash"
TIER1, TIER2 = ["gemini", "mistral"], ["groq", "cloudflare", "openrouter", "failsafe"]  # providers with no key in .env are skipped automatically
TIMEOUT_SECONDS = 90
MAX_OUTPUT_TOKENS = int(os.getenv("MAX_OUTPUT_TOKENS", "8000"))  # a full DLL is long; some free endpoints cut output short by default
RATE_LIMIT_COOLDOWN, DEAD_COOLDOWN = 60, 600  # 429 -> 1 min; 401/403/404 (bad key / wrong model ID) -> 10 min
cooldown_until: dict[str, float] = {}  # provider -> unix time when it may be tried again


def key_for(name: str) -> str:
    if name == "failsafe" and not os.getenv("FAILSAFE_MODEL", "").strip(): return ""  # no model chosen = failsafe disabled
    return os.getenv("GEMINI_API_KEY" if name == "gemini" else OPENAI_COMPAT[name][1], "").strip()


def model_for(name: str) -> str:
    if name == "gemini": return os.getenv("GEMINI_MODEL", GEMINI_DEFAULT_MODEL)
    return os.getenv(OPENAI_COMPAT[name][2], OPENAI_COMPAT[name][3])


def parse_json(text: str) -> dict:
    """Models sometimes wrap JSON in ``` fences or add chatter. Strip that, then require an object."""
    t = re.sub(r"^```(?:json)?\s*|\s*```$", "", (text or "").strip())
    try:
        out = json.loads(t)
    except json.JSONDecodeError:
        a, b = t.find("{"), t.rfind("}")
        if a == -1 or b <= a: raise ValueError("model did not return JSON")
        out = json.loads(t[a:b + 1])
    if not isinstance(out, dict): raise ValueError("model JSON is not an object")
    return out


def call_provider(name: str, system: str, user: str, model: str | None = None, json_mode: bool = True,
                  max_tokens: int | None = None, temperature: float | None = None, schema: dict | None = None) -> tuple[dict, int]:
    """Returns (parsed_json, total_tokens). Raises on failure. `schema` (JSON Schema) is enforced by Gemini; other providers get plain JSON mode."""
    key = key_for(name)
    if not key: raise RuntimeError(f"{name}: API key is missing")
    if name == "gemini":
        from google import genai
        from google.genai import types
        client = genai.Client(api_key=key, http_options=types.HttpOptions(timeout=TIMEOUT_SECONDS * 1000))  # timeout is in ms
        cfg = {"system_instruction": system, "response_mime_type": "application/json", "max_output_tokens": max_tokens or MAX_OUTPUT_TOKENS}
        if schema: cfg["response_json_schema"] = schema  # the model is forced to return this shape: no reliance on parse_json rescue
        if temperature is not None: cfg["temperature"] = temperature
        r = client.models.generate_content(model=model or model_for(name), contents=user, config=cfg)
        return parse_json(r.text), (getattr(r.usage_metadata, "total_token_count", 0) or 0)
    base = OPENAI_COMPAT[name][0].replace("{ACCOUNT}", os.getenv("CLOUDFLARE_ACCOUNT_ID", "").strip())
    if "{ACCOUNT}" in OPENAI_COMPAT[name][0] and "//accounts//" in base.replace("/client/v4/", "//"): raise RuntimeError("CLOUDFLARE_ACCOUNT_ID is missing")
    extra = {"response_format": {"type": "json_object"}} if json_mode else {}
    if temperature is not None: extra["temperature"] = temperature
    r = OpenAI(base_url=base, api_key=key, timeout=TIMEOUT_SECONDS, max_retries=0).chat.completions.create(  # max_retries=0: OUR fallback handles failures
        model=model or model_for(name), max_tokens=max_tokens or MAX_OUTPUT_TOKENS, **extra,
        messages=[{"role": "system", "content": system}, {"role": "user", "content": user}])
    content = r.choices[0].message.content
    if not (content or "").strip(): raise ValueError("empty reply (a reasoning model may have used all its tokens: raise max_tokens)")
    return parse_json(content), (r.usage.total_tokens if r.usage else 0)


def status_of(err: Exception):
    return getattr(err, "status_code", None) or getattr(err, "code", None)  # openai SDK: status_code, google-genai: code


def is_rate_limit(err: Exception) -> bool:
    m = str(err).lower()
    return status_of(err) == 429 or any(k in m for k in ("429", "rate limit", "quota", "resource_exhausted"))


def cooldown_for(err: Exception) -> int:
    if is_rate_limit(err): return RATE_LIMIT_COOLDOWN
    return DEAD_COOLDOWN if status_of(err) in (401, 403, 404) else 0


# ---------- provider health tracking + flags ----------
STATS = {p: dict(calls=0, ok=0, fail=0, consecutive_failures=0, tokens=0, last_ok=None, last_error=None, last_error_at=None,
                 last_error_kind=None, last_latency_ms=None, avg_latency_ms=None) for p in TIER1 + TIER2}
LOG_FILE = Path(__file__).resolve().parent / "logs" / "calls.jsonl"  # one JSON line per provider call (benchmark data). Git-ignored.


def redact(msg: str) -> str:
    for p in TIER1 + TIER2:
        if key_for(p): msg = msg.replace(key_for(p), "***")
    return msg


def error_kind(err: Exception) -> str:
    if is_rate_limit(err): return "rate_limited"
    return "auth_or_model" if status_of(err) in (401, 403, 404) else "other"


def record(name: str, ok: bool, latency_ms: float, tokens: int = 0, err: Exception | None = None, fallback: bool = False):
    s, now = STATS[name], datetime.now(timezone.utc).isoformat(timespec="seconds")
    s["calls"] += 1; s["last_latency_ms"] = int(latency_ms)
    if ok:
        s["ok"] += 1; s["consecutive_failures"] = 0; s["last_ok"] = now; s["tokens"] += tokens
        s["avg_latency_ms"] = int(((s["avg_latency_ms"] or 0) * (s["ok"] - 1) + latency_ms) / s["ok"])
    else:
        s["fail"] += 1; s["consecutive_failures"] += 1; s["last_error_at"] = now
        s["last_error_kind"] = error_kind(err); s["last_error"] = redact(f"{type(err).__name__}: {err}")[:300]
    try:  # logging must never break a request
        LOG_FILE.parent.mkdir(exist_ok=True)
        with open(LOG_FILE, "a", encoding="utf-8") as f:
            f.write(json.dumps({"ts": now, "provider": name, "model": model_for(name), "ok": ok, "latency_ms": int(latency_ms), "tokens": tokens,
                                "http_status": None if ok else status_of(err), "error_kind": None if ok else s["last_error_kind"], "fallback": fallback}, default=str) + "\n")
    except OSError: pass


def provider_status(p: str) -> str:
    """unconfigured | untested | healthy | degraded | rate_limited | dead"""
    if not key_for(p): return "unconfigured"
    s = STATS[p]
    if cooldown_until.get(p, 0) > time.time():
        return {"rate_limited": "rate_limited", "auth_or_model": "dead"}.get(s["last_error_kind"], "degraded")
    if s["calls"] == 0: return "untested"
    return "healthy" if s["consecutive_failures"] == 0 else "degraded"


def flags_for(p: str) -> list[str]:
    s, f = STATS[p], []
    if not key_for(p): f.append("no_key")
    elif s["calls"] == 0: f.append("never_tested")
    if s["consecutive_failures"] >= 3: f.append("3_failures_in_a_row")
    if s["consecutive_failures"] and s["last_error_kind"] == "auth_or_model": f.append("check_key_or_model_id")
    if (s["avg_latency_ms"] or 0) > 30000: f.append("slow")
    return f


def debug_on() -> bool:
    return os.getenv("DEBUG_ENDPOINTS") == "1"


@app.get("/api/health")
def health():
    """Provider status for the UI dots. Never returns keys; error text only when DEBUG_ENDPOINTS=1."""
    out = {p: {"status": provider_status(p), "flags": flags_for(p), "model": model_for(p), "cooldown_seconds": max(0, int(cooldown_until.get(p, 0) - time.time())), **STATS[p]} for p in TIER1 + TIER2}
    if not debug_on():
        for v in out.values(): v.pop("last_error")
    live = [v for v in out.values() if v["status"] != "unconfigured"]
    return {"ok": True, "active": active_provider(), "all_active": bool(live) and all(v["status"] == "healthy" for v in live), "providers": out}


@app.get("/api/debug/probe-all")
def probe_all():
    """Tiny real call to EVERY configured provider at once (cheap on free quotas). Needs DEBUG_ENDPOINTS=1."""
    if not debug_on(): return JSONResponse({"error": "disabled"}, status_code=404)

    def one(p):
        t0 = time.time()
        try:
            _, tokens = call_provider(p, "Reply with JSON only.", 'Return exactly {"ok": true}')
            record(p, True, (time.time() - t0) * 1000, tokens); cooldown_until.pop(p, None)
            return p, {"ok": True, "latency_ms": int((time.time() - t0) * 1000)}
        except Exception as e:
            cd = cooldown_for(e)
            if cd: cooldown_until[p] = time.time() + cd
            record(p, False, (time.time() - t0) * 1000, err=e)
            return p, {"ok": False, "error_kind": error_kind(e), "http_status": status_of(e), "error": redact(str(e))[:300]}
    targets = [p for p in TIER1 + TIER2 if key_for(p)]
    with ThreadPoolExecutor(max_workers=max(1, len(targets))) as ex: results = dict(ex.map(one, targets))
    return {"all_active": bool(results) and all(r["ok"] for r in results.values()), "results": results}


@app.get("/api/debug/provider/{name}")
def debug_provider(name: str):
    """One tiny JSON call on ONE provider, no fallback. Shows the real error. Needs DEBUG_ENDPOINTS=1."""
    if not debug_on(): return JSONResponse({"error": "disabled"}, status_code=404)
    if name not in TIER1 + TIER2: return JSONResponse({"error": "unknown provider"}, status_code=404)
    t0, base = time.time(), {"provider": name, "model": model_for(name)}
    try:
        parsed, tokens = call_provider(name, "Reply with JSON only.", 'Return exactly {"ok": true}')
        record(name, True, (time.time() - t0) * 1000, tokens)
        return {**base, "ok": True, "latency_ms": int((time.time() - t0) * 1000), "tokens": tokens, "reply": parsed}
    except Exception as e:
        record(name, False, (time.time() - t0) * 1000, err=e)
        return {**base, "ok": False, "latency_ms": int((time.time() - t0) * 1000), "error_type": type(e).__name__, "http_status": status_of(e), "error": redact(str(e))[:600]}


# ---------- ILAW drafting pipeline (see pipeline.py) ----------
def active_provider() -> str | None:
    """The ONE provider used for every AI call. ACTIVE_PROVIDER in backend/.env picks it; otherwise the first provider that has a key.
    There is no silent fallback: if it fails, the request fails and the teacher's inputs stay on screen."""
    configured = [p for p in TIER1 + TIER2 if key_for(p)]
    want = os.getenv("ACTIVE_PROVIDER", "").strip().lower()
    return want if want in configured else (configured[0] if configured else None)


class RateLimited(RuntimeError):
    """Raised BEFORE any request is made while the single model is cooling down after a 429 (so no quota is wasted)."""


def cooldown_left(p: str | None = None) -> int:
    p = p or active_provider() or ""
    return max(0, int(cooldown_until.get(p, 0) - time.time()))


def call_task(task: str, system: str, user: str, schema: dict | None = None) -> dict:
    """task: 'extract' | 'generate' | 'regenerate' | 'review' | legacy 'logic' / 'grammar'. All use the same single model."""
    p = active_provider()
    if not p: raise RuntimeError("no AI provider has an API key (backend/.env)")
    if cooldown_left(p) and STATS[p]["last_error_kind"] == "rate_limited": raise RateLimited("429 rate limit: cooling down, no request was sent")
    t0 = time.time()
    try:
        parsed, tokens = call_provider(p, system, user, schema=schema, temperature=0.2 if task == "review" else None)
        record(p, True, (time.time() - t0) * 1000, tokens)
        return parsed
    except Exception as e:
        cd = cooldown_for(e)
        if cd: cooldown_until[p] = time.time() + cd
        record(p, False, (time.time() - t0) * 1000, err=e)
        log.warning("task=%s provider=%s FAILED err=%s", task, p, redact(str(e))[:200])
        raise


_configured = [p for p in TIER1 + TIER2 if key_for(p)]
if len(_configured) > 1: log.warning("More than one AI key is set (%s). Only '%s' is used. Remove the others from backend/.env or set ACTIVE_PROVIDER.", ", ".join(_configured), active_provider())


class ExtractReq(BaseModel):
    moduleText: str = Field("", max_length=200_000)


class DraftReq(BaseModel):
    confirmed: dict = {}      # {"competencies": [...], "objectives": [...], "references": [...], "topic": [...]}  (teacher-confirmed)
    answers: dict = {}        # {"intention": "...", "preLesson": "...", "flow": ["session 1", ...], "formative": "...", ...}
    moduleText: str = Field("", max_length=200_000)
    mode: str = "weekly" 


class GenerateDraftReq(BaseModel):
    header: dict = {}                 # teacher-typed: lessonTitle, learningArea, teacherName, gradeSection, noOfSessions, references
    mode: str = "weekly"
    confirmed: dict = {}              # teacher-confirmed competencies/standards/objectives/references (with a module: verbatim quotes; without: typed by the teacher)
    moduleDigest: dict | None = None  # the result of /api/extract-intentions; None = no-module mode
    topic: str = Field("", max_length=3000)
    notes: str = Field("", max_length=5000)
    answers: dict = {}                # anything the teacher already wrote (preLesson, flow[], learnerContext, ...): kept as-is, never overwritten


def ai_error_response(e: Exception, where: str = "pipeline") -> JSONResponse:
    if isinstance(e, ValueError): return JSONResponse({"error": str(e)}, status_code=400)
    if isinstance(e, pipeline.DraftFailed): return JSONResponse({"error": str(e)}, status_code=502)
    log.warning("%s FAILED err=%s", where, redact(str(e))[:200])
    if is_rate_limit(e):
        wait = cooldown_left() or RATE_LIMIT_COOLDOWN
        return JSONResponse({"error": f"Naabot na ang limit ng AI. Subukan muli sa loob ng mga {wait} segundo. Nanatili ang lahat ng input at draft mo.", "retryAfter": wait},
                            status_code=429, headers={"Retry-After": str(wait)})
    return JSONResponse({"error": "Hindi gumana ang AI ngayon. Subukan muli mamaya."}, status_code=502)


def run_pipeline(fn, *args):
    try: return fn(*args)
    except Exception as e: return ai_error_response(e, fn.__name__)


@app.post("/api/extract-intentions")
def extract_intentions(req: ExtractReq):
    """Stage 1: pull competencies/objectives/topic/references from the module as VERIFIED verbatim quotes."""
    return run_pipeline(pipeline.extract_intentions, req.moduleText, call_task)


@app.post("/api/generate-draft")
def generate_draft_ep(req: GenerateDraftReq):
    """ONE request: write every section the teacher did not fill. Returns {draft, notes, check, usage}."""
    if not active_provider(): return JSONResponse({"error": "Walang naka-set na AI provider. Ilagay ang API key sa backend/.env."}, status_code=503)
    return run_pipeline(pipeline.generate_draft, req.model_dump(), call_task)


@app.post("/api/draft")
def draft(req: DraftReq):
    """Stages 2-4: organize teacher answers, grammar pass, deterministic check. Locked fields come only from `confirmed`."""
    return run_pipeline(pipeline.build_draft, req.confirmed, req.answers, req.moduleText, call_task, req.mode)


@app.post("/api/check-draft")
def check_draft_ep(body: dict):
    """Re-run the deterministic check after the teacher edits. Body: {"draft": {...}, "confirmed": {...}, "moduleText": ""}"""
    if not body.get("confirmed"):  # no confirmed items sent: rebuild them from the draft's own locked fields (this is what the UI does after edits)
        try: return pipeline.recheck(body.get("draft") or {}, body.get("moduleDigest"))
        except ValueError as e: return JSONResponse({"error": str(e)}, status_code=400)
    try: conf = pipeline.make_conf(body.get("confirmed") or {}, str(body.get("mode") or "weekly"))
    except ValueError as e: return JSONResponse({"error": str(e)}, status_code=400)
    return pipeline.check_draft(body.get("draft") or {}, conf, str(body.get("moduleText") or ""))

@app.post("/api/review-draft")
def review_draft_ep(body: dict):
    """Advisory AI review against the Learning Design Principles. Body: {"draft": {...}}"""
    if not active_provider(): return JSONResponse({"error": "Walang naka-set na AI provider. Ilagay ang API key sa backend/.env."}, status_code=503)
    return run_pipeline(pipeline.review_draft, body.get("draft") or {}, call_task)


class QuickGenerateReq(BaseModel):
    header: dict = {}
    mode: str = "weekly"
    topic: str = Field("", max_length=3000)
    notes: str = Field("", max_length=5000)
    moduleText: str = Field("", max_length=200_000)
    confirmed: dict | None = None
    moduleDigest: dict | None = None
    answers: dict = {}


@app.post("/api/quick-generate")
def quick_generate_ep(req: QuickGenerateReq):
    """Unified endpoint: works both WITH an uploaded module (extracts verified quotes if digest not already provided, then drafts into the ILAW template)
    and WITHOUT an uploaded document (generates directly from topic/header into the ILAW template)."""
    if not active_provider():
        return JSONResponse({"error": "Walang naka-set na AI provider. Ilagay ang API key sa backend/.env."}, status_code=503)
    try:
        digest = req.moduleDigest
        mod_text = (req.moduleText or "").strip()
        if mod_text and not digest:
            digest = pipeline.extract_intentions(mod_text, call_task)

        confirmed = dict(req.confirmed) if req.confirmed is not None else {}
        if digest and req.confirmed is None:
            # nothing confirmed was sent at all: default to the verified module quotes. If the teacher UNCHECKED everything, that is respected (the request is rejected below).
            one = lambda k: digest.get(k) or []
            confirmed = {k: ([one(k), [], [], [], []] if req.mode == "daily" else one(k)) for k in ("competencies", "standards", "objectives")}
            confirmed["references"] = one("references")

        topic_str = (req.topic or "").strip() or str((req.header or {}).get("lessonTitle") or "").strip()
        if not digest:
            # No module and the teacher typed no competency/objectives: leave a VISIBLE placeholder (never an invented competency).
            # The structure check fails on it until the teacher writes the real one from the MATATAG guide.
            for key, ph in (("competencies", pipeline.NEEDS_INPUT + "Learning Competency mula sa MATATAG curriculum guide.]"), ("objectives", pipeline.NEEDS_INPUT + "Learning Objectives.]")):
                v = confirmed.get(key)
                has = any(x for d in v for x in d) if (v and isinstance(v[0], list)) else bool(v)
                if not has: confirmed[key] = [[ph], [], [], [], []] if req.mode == "daily" else [ph]
            if req.mode == "daily" and "standards" not in confirmed: confirmed["standards"] = [[], [], [], [], []]

        header = dict(req.header or {})  # header values stay exactly as typed: blanks are reported by the check, never filled with made-up names
        if not str(header.get("lessonTitle") or "").strip() and topic_str: header["lessonTitle"] = topic_str[:120]

        ctx = {
            "header": header,
            "mode": req.mode,
            "confirmed": confirmed,
            "moduleDigest": digest,
            "topic": topic_str,
            "notes": req.notes,
            "answers": req.answers or {},
        }
        res = pipeline.generate_draft(ctx, call_task)
        res["digest"] = digest
        return res
    except Exception as e:
        return ai_error_response(e, "quick_generate")


class RegenerateReq(BaseModel):
    draft: dict
    targets: list[str] = Field(default_factory=list, max_length=20)   # leaf paths, e.g. "experience.preLesson", "experience.flow.1"
    suggestion: str = Field("", max_length=1500)                      # optional teacher instruction: "make it more hands-on"
    moduleDigest: dict | None = None
    topic: str = Field("", max_length=3000)
    notes: str = Field("", max_length=5000)


@app.post("/api/regenerate")
def regenerate_ep(req: RegenerateReq):
    """ONE request rewrites every chosen, unlocked section (optionally following the teacher's suggestion). Returns {draft, changed, skipped, check, usage}."""
    if not active_provider(): return JSONResponse({"error": "Walang naka-set na AI provider. Ilagay ang API key sa backend/.env."}, status_code=503)
    return run_pipeline(pipeline.regenerate_sections, req.model_dump(), call_task)


# ---------- reference-file text extraction ----------
@app.post("/api/extract-text")
async def extract_text(file: UploadFile = File(...)):
    data = await file.read()
    if len(data) > 20 * 1024 * 1024: return JSONResponse({"error": "Masyadong malaki ang file (max 20MB)."}, status_code=413)
    name = (file.filename or "").lower()
    try:
        if name.endswith(".pdf"):
            from pypdf import PdfReader
            text = "\n".join((p.extract_text() or "") for p in PdfReader(BytesIO(data)).pages[:80])
        elif name.endswith(".docx"):
            from docx import Document
            d = Document(BytesIO(data))
            text = "\n".join([p.text for p in d.paragraphs] + [c.text for t in d.tables for r in t.rows for c in r.cells])  # include table cells
        elif name.endswith(".pptx"):
            from pptx import Presentation
            text = "\n".join(sh.text_frame.text for s in Presentation(BytesIO(data)).slides for sh in s.shapes if sh.has_text_frame)
        elif name.endswith((".txt", ".md", ".csv", ".json")):
            text = data.decode("utf-8", errors="ignore")
        else:
            return JSONResponse({"error": "Hindi suportado ang file na ito (.doc/.ppt na luma). I-save bilang .docx/.pptx."}, status_code=415)
    except Exception as e:
        return JSONResponse({"error": f"Hindi mabasa ang file: {str(e)[:100]}"}, status_code=422)
    return {"name": file.filename, "textContent": text.strip()[:60000]}


# ---------- DOCX export (simplified layout: NOT identical to the original docx-export.ts) ----------
# ---------- DOCX export (current ILAW draft structure) ----------
@app.post("/api/export-docx")
def export_docx(dll: dict):
    from docx import Document
    from docx.shared import Inches, Pt, RGBColor
    from docx.enum.section import WD_ORIENT
    from docx.enum.table import WD_TABLE_ALIGNMENT, WD_CELL_VERTICAL_ALIGNMENT
    from docx.oxml import OxmlElement
    from docx.oxml.ns import qn

    if not isinstance(dll, dict) or not isinstance(dll.get("header"), dict):
        return JSONResponse(
            {"error": "Walang valid na ILAW draft na ie-export."},
            status_code=400
        )

    doc = Document()

    section = doc.sections[0]
    section.orientation = WD_ORIENT.LANDSCAPE
    section.page_width, section.page_height = (
        section.page_height,
        section.page_width
    )
    section.top_margin = Inches(0.55)
    section.bottom_margin = Inches(0.55)
    section.left_margin = Inches(0.6)
    section.right_margin = Inches(0.6)

    normal = doc.styles["Normal"]
    normal.font.name = "Arial"
    normal.font.size = Pt(9)
    normal.paragraph_format.space_after = Pt(3)

    def value(section_name, field):
        leaf = ((dll.get(section_name) or {}).get(field) or {})

        if isinstance(leaf, dict):
            if leaf.get("days") is not None:
                return "\n".join(
                    f"Day {i + 1}: {str(day or '')}"
                    for i, day in enumerate(leaf.get("days") or [])
                )

            return str(leaf.get("text") or "")

        return str(leaf or "")

    def shade(cell, fill):
        props = cell._tc.get_or_add_tcPr()
        shd = OxmlElement("w:shd")
        shd.set(qn("w:fill"), fill)
        props.append(shd)

    def set_cell_text(cell, text, bold=False, color=None):
        cell.text = ""

        for i, line in enumerate(str(text or "").split("\n")):
            p = cell.paragraphs[0] if i == 0 else cell.add_paragraph()
            p.paragraph_format.space_after = Pt(2)

            run = p.add_run(line)
            run.bold = bold
            run.font.name = "Arial"
            run.font.size = Pt(9)

            if color:
                run.font.color.rgb = RGBColor(*color)

        cell.vertical_alignment = WD_CELL_VERTICAL_ALIGNMENT.TOP

    def section_table(title, rows):
        table = doc.add_table(rows=0, cols=2)
        table.style = "Table Grid"
        table.alignment = WD_TABLE_ALIGNMENT.CENTER
        table.autofit = False

        table.columns[0].width = Inches(2.25)
        table.columns[1].width = Inches(7.55)

        for label, content in rows:
            cells = table.add_row().cells

            cells[0].width = Inches(2.25)
            cells[1].width = Inches(7.55)

            set_cell_text(cells[0], label, bold=True)
            set_cell_text(cells[1], content)

            shade(cells[0], "F5EBE0")

        band = doc.add_table(rows=1, cols=1)
        band.style = "Table Grid"

        set_cell_text(
            band.cell(0, 0),
            title,
            bold=True,
            color=(255, 255, 255)
        )

        shade(band.cell(0, 0), "C1622B")

        band._tbl.addnext(table._tbl)

    section_table("HEADER", [
        ("Lesson Title", value("header", "lessonTitle")),
        ("Learning Area/s", value("header", "learningArea")),
        ("Name of Teacher/s", value("header", "teacherName")),
        ("Grade Level and Section", value("header", "gradeSection")),
        ("No. of Sessions", value("header", "noOfSessions")),
        ("References", value("header", "references")),
    ])

    section_table("Intentions.", [
        ("Learning Competency", value("intentions", "competencies")),
        ("Curriculum Standards", value("intentions", "standards")),
        ("Learning Objectives", value("intentions", "objectives")),
        ("Learner Context", value("intentions", "learnerContext")),
    ])

    flow = []

    for i, item in enumerate(
        (dll.get("experience") or {}).get("flow") or []
    ):
        text = item.get("text", "") if isinstance(item, dict) else str(item)
        flow.append(f"Sesyon {i + 1}: {text}")

    section_table("Learning Experience.", [
        ("Pre-Lesson", value("experience", "preLesson")),
        ("Flow", "\n".join(flow)),
        ("Learning Resources", value("experience", "learningResources")),
        ("Opportunities for integration", value("experience", "integration")),
    ])

    section_table("Assessment.", [
        ("Formative Assessment", value("assessment", "formative"))
    ])

    section_table("Ways Forward", [
        ("Extended learning opportunities",
         value("waysForward", "extendedLearning")),
        ("Reflections", value("waysForward", "reflections")),
    ])

    prepared = doc.add_paragraph()
    prepared.paragraph_format.space_before = Pt(10)

    run = prepared.add_run(
        "Prepared by: " + value("header", "teacherName")
    )
    run.bold = True
    run.font.name = "Arial"
    run.font.size = Pt(9)

    buf = BytesIO()
    doc.save(buf)

    filename_base = (
        re.sub(
            r"[^A-Za-z0-9_-]+",
            "-",
            value("header", "lessonTitle")
        ).strip("-")[:60] or "Lesson-Plan"
    )

    return Response(
        buf.getvalue(),
        media_type="application/vnd.openxmlformats-officedocument.wordprocessingml.document",
        headers={
            "Content-Disposition":
            f'attachment; filename="Bear-Light-{filename_base}.docx"'
        }
    )
# ---------- serve frontend (keep LAST) ----------
FRONTEND = Path(__file__).resolve().parent.parent / "frontend"

if FRONTEND.exists():
    app.mount("/", StaticFiles(directory=FRONTEND, html=True), name="frontend")