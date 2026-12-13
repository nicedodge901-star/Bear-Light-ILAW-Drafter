"""Bear-Light ILAW pipeline: extract -> organize -> grammar -> check.
Structure follows the school-issued ILAW template (HEADER, Intentions, Learning Experience, Assessment, Ways Forward),
Weekly or Daily (Daily splits competency/standards/objectives into Day 1-5).
Rules are enforced in CODE, not only in prompts:
  * competencies/standards/objectives come ONLY from the module (verbatim quotes, verified) and are locked
  * a blank teacher answer stays blank: the AI is never asked to fill it
  * the AI may not add numbers; the grammar pass may not add or drop content
`call(task, system, user) -> dict` is injected (main.py supplies it), so this file runs in tests with no API keys."""
import copy, json, re

from prompts import EXTRACT_PROMPT, ORGANIZE_PROMPT, GRAMMAR_PROMPT, REVIEW_ILAW_PROMPT, GENERATE_PROMPT, REGENERATE_PROMPT

ORGANIZABLE = ["preLesson", "learningResources", "integration", "formative", "extendedLearning"]
TEACHER_ONLY = ["learnerContext", "reflections"]
HEADER = ["lessonTitle", "learningArea", "teacherName", "gradeSection", "noOfSessions"]
LOCKED = ("competencies", "standards", "objectives")
PLACEHOLDER = re.compile(r"^\s*(string|tbd|todo|lorem ipsum.*|\[.*\]|\.\.\.)\s*$", re.I)  # "N/A" is a legitimate answer, so it is NOT here
NUM = re.compile(r"\d+(?:[.,]\d+)?")
MODULE_CHARS = 60000  # how much module text the extractor sees
NEEDS_INPUT = "[Isulat ang "  # visible placeholder for a competency/objective nobody typed and no module supplied: never invented by the AI
NOTE = "Istruktura at integridad lang ang sinusuri. Hindi nito pinapatunayan ang kalidad ng nilalaman o ang opisyal na pag-apruba ng DepEd."


def norm(s) -> str:
    return re.sub(r"\s+", " ", str(s or "")).strip().lower()


def toks(s) -> list[str]:
    return re.findall(r"\w+", str(s or "").lower())


def new_numbers(allowed_text: str, new_text: str) -> set:
    return set(NUM.findall(new_text)) - set(NUM.findall(allowed_text))


def _clean_list(v) -> list[str]:
    if isinstance(v, str): v = [v]
    return [str(x).strip() for x in (v or []) if str(x).strip()]


def _by_day(v) -> list[list[str]]:
    if not isinstance(v, list) or any(not isinstance(x, list) for x in v):  # a flat list of strings would silently become one item per day
        raise ValueError("Sa Daily format, kailangan ng listahan para sa bawat araw (Day 1 hanggang Day 5).")
    days = [_clean_list(x) for x in v][:5]
    return days + [[] for _ in range(5 - len(days))]


def make_conf(confirmed: dict, mode: str = "weekly") -> dict:
    """Normalize the teacher-confirmed items. Daily mode: competencies/standards/objectives are 5 lists (Day 1-5)."""
    c, daily = confirmed or {}, mode == "daily"
    conf = {"mode": "daily" if daily else "weekly", "references": _clean_list(c.get("references")), "topic": _clean_list(c.get("topic"))}
    for k in LOCKED:
        if daily: conf[k + "_days"] = _by_day(c.get(k) or []); conf[k] = [x for d in conf[k + "_days"] for x in d]
        else: conf[k + "_days"] = None; conf[k] = _clean_list(c.get(k))
    return conf


# ---------- stage 1: extract (module -> verified verbatim quotes) ----------
def extract_intentions(module_text: str, call) -> dict:
    text = (module_text or "").strip()
    if len(text) < 200: raise ValueError("Masyadong maikli o hindi mabasa ang module. Subukan ang ibang file.")
    parsed = call("logic", EXTRACT_PROMPT, 'MODULE TEXT:\n"""\n' + text[:MODULE_CHARS] + '\n"""')
    hay, out, dropped = norm(text), {}, 0
    for key in ("topic", "competencies", "standards", "objectives", "references", "content"):
        keep, seen = [], set()
        for q in _clean_list(parsed.get(key))[:12]:
            n = norm(q)
            if len(q) <= 600 and n in hay and n not in seen: keep.append(q); seen.add(n)  # must literally exist in the module
            else: dropped += 1
        out[key] = keep
    out["dropped"] = dropped
    return out


# ---------- stage 2: organize (teacher answers -> clearer text, nothing invented) ----------
def organize(seed: dict, flow_in: list, locked: dict, call) -> tuple[dict, list]:
    """Returns (organized, notes). Falls back to the teacher's own text whenever the AI output breaks a rule."""
    organized, notes = {}, []
    if not seed and not flow_in: return organized, notes
    payload = json.dumps({"locked_context": locked, "teacher_answers": {**seed, "flow": flow_in}}, ensure_ascii=False)
    allowed = payload + " " + " ".join(str(i + 1) for i in range(len(flow_in)))  # session numbers 1..n are allowed
    parsed = call("logic", ORGANIZE_PROMPT, payload)
    for k, own in seed.items():
        v = parsed.get(k)
        if not isinstance(v, str) or not v.strip(): continue
        v = v.strip()
        if new_numbers(allowed, v): notes.append({"field": k, "message": "Nagdagdag ang AI ng numero na wala sa sagot mo. Pinanatili ang orihinal mong teksto."})
        elif len(toks(v)) > 2.5 * len(toks(own)) + 10: notes.append({"field": k, "message": "Masyadong humaba ang gawa ng AI. Pinanatili ang orihinal mong teksto."})
        else: organized[k] = v
    if flow_in:
        fl = parsed.get("flow")
        ok = isinstance(fl, list) and len(fl) == len(flow_in) and all(isinstance(x, str) and x.strip() for x in fl)
        if ok and not any(new_numbers(allowed, x) for x in fl): organized["flow"] = [x.strip() for x in fl]
        else: notes.append({"field": "flow", "message": "Hindi tugma ang resulta ng AI sa mga sesyon mo. Pinanatili ang orihinal mong teksto."})
    return organized, notes


# ---------- stage 3: grammar (may fix words, may not change content) ----------
def grammar_ok(old: str, new: str) -> bool:
    if new_numbers(old, new): return False
    o, n = toks(old), toks(new)
    if not o or not n or not 0.75 <= len(n) / len(o) <= 1.3: return False
    so, sn = set(o), set(n)
    return len(so & sn) / len(so) >= 0.6 and len(sn - so) / len(sn) <= 0.4


def grammar_pass(texts: dict, call) -> tuple[dict, list]:
    if not texts: return {}, []
    parsed = call("grammar", GRAMMAR_PROMPT, json.dumps(texts, ensure_ascii=False))
    got = parsed.get("fields") if isinstance(parsed.get("fields"), dict) else parsed
    out, notes = {}, []
    for k, old in texts.items():
        new = got.get(k)
        if isinstance(new, str) and new.strip() and grammar_ok(old, new.strip()): out[k] = new.strip()
        else:
            out[k] = old
            if isinstance(new, str) and new.strip() and new.strip() != old: notes.append({"field": k, "message": "Binago ng grammar check ang nilalaman, kaya hindi ito tinanggap."})
    return out, notes


# ---------- assemble ----------
def build_draft(confirmed: dict, answers: dict, module_text: str, call, mode: str = "weekly") -> dict:
    conf = make_conf(confirmed, mode)
    if not conf["competencies"] or not conf["objectives"]:
        raise ValueError("Kumpirmahin muna ang Learning Competency at Learning Objectives mula sa module.")
    answers = answers or {}
    own = lambda k: str(answers.get(k) or "").strip()
    seed = {k: own(k) for k in ORGANIZABLE if own(k)}
    flow_in = _clean_list(answers.get("flow"))
    notes = []

    try: organized, n = organize(seed, flow_in, {k: conf[k] for k in LOCKED}, call); notes += n
    except Exception: organized = {}; notes.append({"field": "*", "message": "Hindi gumana ang AI sa pag-aayos. Ang mismong sagot mo ang ginamit."})

    texts = {k: organized.get(k) or seed[k] for k in ORGANIZABLE if k in seed}
    texts.update({k: own(k) for k in TEACHER_ONLY if own(k)})
    for i, s in enumerate(organized.get("flow") or flow_in): texts[f"flow.{i}"] = s
    try: fixed, n = grammar_pass(texts, call); notes += n
    except Exception: fixed = dict(texts); notes.append({"field": "*", "message": "Hindi gumana ang grammar check. Hindi naayos ang baybay at balarila."})

    def leaf(key, fallback, ai_text=None):
        base = ai_text or fallback
        return {"text": fixed.get(key, base), "source": "ai-organized" if ai_text else "teacher", "grammarFixed": fixed.get(key, base) != base}

    hay = norm(module_text)
    in_module = lambda items: (not hay) or all(norm(x) in hay for x in items)

    def locked_leaf(k):
        src = "extracted" if in_module(conf[k]) else "teacher-edited"
        if conf[k + "_days"] is not None: return {"text": "", "days": ["\n".join(d) for d in conf[k + "_days"]], "source": src}
        return {"text": "\n".join(conf[k]), "source": src}

    flow_ai = organized.get("flow")
    flow = [leaf(f"flow.{i}", s, flow_ai[i] if flow_ai else None) for i, s in enumerate(flow_ai or flow_in)]
    refs_own = own("references")
    draft = {
        "mode": conf["mode"],
        "header": {**{k: {"text": own(k), "source": "teacher"} for k in HEADER},
                   "references": {"text": refs_own or "\n".join(conf["references"]), "source": "teacher" if refs_own else "extracted"}},
        "intentions": {**{k: locked_leaf(k) for k in LOCKED}, "learnerContext": leaf("learnerContext", own("learnerContext"))},
        "experience": {"preLesson": leaf("preLesson", own("preLesson"), organized.get("preLesson")), "flow": flow,
                       "learningResources": leaf("learningResources", own("learningResources"), organized.get("learningResources")),
                       "integration": leaf("integration", own("integration"), organized.get("integration"))},
        "assessment": {"formative": leaf("formative", own("formative"), organized.get("formative"))},
        "waysForward": {"extendedLearning": leaf("extendedLearning", own("extendedLearning"), organized.get("extendedLearning")),
                        "reflections": leaf("reflections", own("reflections"))},
    }
    return {"draft": draft, "notes": notes, "check": check_draft(draft, conf, module_text)}


# ---------- stage 4: deterministic check (no AI) ----------
def check_draft(draft: dict, conf: dict, module_text: str = "") -> dict:
    flags = []
    flag = lambda level, field, msg: flags.append({"level": level, "field": field, "message": msg})
    g = lambda s, k: (draft.get(s) or {}).get(k) or {}
    txt = lambda s, k: str(g(s, k).get("text") or "").strip()
    hay = norm(module_text)

    for k in LOCKED:  # locked-field integrity: the saved text must equal what the teacher confirmed
        leaf, days = g("intentions", k), conf.get(k + "_days")
        saved = leaf.get("days") if days is not None else txt("intentions", k)
        expected = ["\n".join(d) for d in days] if days is not None else "\n".join(conf[k])
        if saved != expected or leaf.get("source") in ("ai-organized", "ai-drafted"):
            flag("fail", f"intentions.{k}", "Nabago ang naka-lock na field. Dapat kapareho ito ng kinumpirma mula sa module.")
        if any(x.startswith(NEEDS_INPUT) for x in conf[k]): flag("fail", f"intentions.{k}", "Placeholder pa lang ito. Isulat ang opisyal na laman mula sa MATATAG curriculum guide (o mag-upload ng module).")
        elif leaf.get("source") == "unverified": flag("warn", f"intentions.{k}", "Hindi na-verify sa module: ikaw ang nagsulat nito. Ikumpara sa opisyal na curriculum guide.")
        for item in conf[k] if hay else []:
            if norm(item) not in hay: flag("warn", f"intentions.{k}", f"Hindi makita nang eksakto sa module (na-edit ba?): \"{item[:60]}\"")
        if days is not None and k != "standards":
            for i, d in enumerate(days):
                if not d: flag("warn", f"intentions.{k}", f"Walang {k} para sa Day {i + 1}.")
    if not conf["standards"]: flag("warn", "intentions.standards", "Walang Curriculum Standards na nakumpirma.")

    for s, k, label in [("header", "lessonTitle", "Lesson Title"), ("header", "learningArea", "Learning Area/s"), ("header", "teacherName", "Name of Teacher/s"),
                        ("header", "gradeSection", "Grade Level and Section"), ("header", "noOfSessions", "No. of Sessions"),
                        ("experience", "preLesson", "Pre-Lesson"), ("assessment", "formative", "Formative Assessment")]:
        v = txt(s, k)
        if not v: flag("fail", f"{s}.{k}", f"Walang laman: {label}.")
        elif PLACEHOLDER.match(v): flag("fail", f"{s}.{k}", f"Placeholder lang ang laman ng {label}.")

    flow = [str(x.get("text") or "").strip() for x in (draft.get("experience") or {}).get("flow") or []]
    if not any(flow): flag("fail", "experience.flow", "Walang laman: Flow.")
    n = NUM.search(txt("header", "noOfSessions"))
    if n and flow and int(float(n.group().replace(",", "."))) != len(flow): flag("warn", "experience.flow", f"{len(flow)} sesyon ang nasa Flow pero {n.group()} ang nakalagay sa No. of Sessions.")
    for s, k, label in [("header", "references", "References"), ("intentions", "learnerContext", "Learner Context"), ("experience", "learningResources", "Learning Resources"),
                        ("experience", "integration", "Opportunities for integration (isulat ang N/A kung wala)"), ("waysForward", "extendedLearning", "Extended learning opportunities")]:
        if not txt(s, k): flag("warn", f"{s}.{k}", f"Walang laman: {label}.")

    fails, warns = sum(f["level"] == "fail" for f in flags), sum(f["level"] == "warn" for f in flags)
    open_flags = count_open_flags(draft)  # AI-declared or detected claims the teacher has not yet accepted, edited or removed
    return {"status": "fail" if fails else ("review" if warns or open_flags else "pass"), "fail": fails, "warn": warns, "openFlags": open_flags, "flags": flags, "note": NOTE}


def iter_leaves(draft: dict):
    for sec in draft.values():
        if not isinstance(sec, dict): continue
        for v in sec.values():
            for leaf in (v if isinstance(v, list) else [v]):
                if isinstance(leaf, dict) and "text" in leaf: yield leaf


def count_open_flags(draft: dict) -> int:
    return sum(1 for leaf in iter_leaves(draft) for f in leaf.get("flags") or [] if isinstance(f, dict) and f.get("status") == "open")


# ---------- optional: advisory AI review (quotes are verified against the draft) ----------
def flat_text(draft: dict) -> str:
    lines = []
    for sec, fields in draft.items():
        if not isinstance(fields, dict): continue
        for k, v in fields.items():
            if isinstance(v, list): lines += [f"{sec}.{k}.{i + 1}: {x.get('text', '')}" for i, x in enumerate(v)]
            elif isinstance(v, dict) and v.get("days") is not None: lines += [f"{sec}.{k}.day{i + 1}: {t}" for i, t in enumerate(v["days"])]
            elif isinstance(v, dict): lines.append(f"{sec}.{k}: {v.get('text', '')}")
    return "\n".join(lines)


def review_draft(draft: dict, call) -> dict:
    flat = flat_text(draft)
    parsed = call("review", REVIEW_ILAW_PROMPT, "DRAFT TO REVIEW:\n\n" + flat)
    hay, flags = norm(flat), []
    for f in (parsed.get("flags") or [])[:10]:
        if not isinstance(f, dict): continue
        quote = str(f.get("quote") or "").strip()[:300]
        verified = (not quote) or norm(quote) in hay
        flags.append({"level": "fail" if f.get("level") == "fail" and verified else "warn", "field": str(f.get("field") or "")[:60], "check": f.get("check"),
                      "quote": quote, "quote_verified": verified, "message": str(f.get("message") or "")[:300]})
    fails = sum(f["level"] == "fail" for f in flags)
    return {"verdict": "problems" if fails else ("review" if flags else "ok"), "fail": fails, "warn": len(flags) - fails, "flags": flags}


# ---------- generate (AI-drafted sections, flags verified by code) ----------
PROMPT_VERSION = "gen-1"
FLAG_KINDS = ("assumption", "unverified-fact", "resource", "class-context", "not-in-module")
GEN_FIELDS = ["preLesson", "learningResources", "integration", "formative", "extendedLearning"]
MAX_FLAGS_PER_LEAF = 4
MAX_SESSIONS = 10


class DraftFailed(Exception):
    """The model could not give a usable draft (after the one allowed retry). The teacher's inputs are untouched."""


_FLAG = {"type": "object", "properties": {"quote": {"type": "string"}, "kind": {"type": "string", "enum": list(FLAG_KINDS)}, "note": {"type": "string"}}, "required": ["quote", "kind", "note"]}
_GROUND = {"type": "object", "properties": {"quote": {"type": "string"}, "module_quote": {"type": "string"}}, "required": ["quote", "module_quote"]}
_LEAF = {"type": "object", "properties": {"text": {"type": "string"}, "flags": {"type": "array", "items": _FLAG}, "grounded": {"type": "array", "items": _GROUND}}, "required": ["text", "flags", "grounded"]}
GENERATE_SCHEMA = {"type": "object", "properties": {"fields": {"type": "object", "properties": {**{k: _LEAF for k in GEN_FIELDS}, "flow": {"type": "array", "items": _LEAF}},
                                                          "required": GEN_FIELDS + ["flow"]}}, "required": ["fields"]}


def _unpending(v):
    """Drop NEEDS_INPUT placeholders (flat list or per-day lists) before anything is shown to the model."""
    if v and isinstance(v[0], list): return [[x for x in d if not x.startswith(NEEDS_INPUT)] for d in v]
    return [x for x in v if not x.startswith(NEEDS_INPUT)]


def make_digest(d) -> dict:
    """The module, reduced to the verified verbatim quotes from extract_intentions. This is all the generator ever sees of the module."""
    d = d if isinstance(d, dict) else {}
    return {k: _clean_list(d.get(k))[:12] for k in ("topic", "competencies", "standards", "objectives", "references", "content")}


def digest_text(digest: dict | None) -> str:
    return "\n".join(x for v in (digest or {}).values() for x in v)


def _sessions(raw: str) -> int:
    m = NUM.search(str(raw or ""))
    n = int(float(m.group().replace(",", "."))) if m else 0
    if not 1 <= n <= MAX_SESSIONS: raise ValueError(f"Ilagay ang No. of Sessions (1 hanggang {MAX_SESSIONS}).")
    return n


def _raw_leaf(v, name: str) -> dict:
    if not isinstance(v, dict) or not isinstance(v.get("text"), str) or not v["text"].strip() or PLACEHOLDER.match(v["text"]): raise ValueError(f"{name}: walang laman o placeholder")
    return {"text": v["text"].strip(), "flags": [f for f in (v.get("flags") or []) if isinstance(f, dict)], "grounded": [g for g in (v.get("grounded") or []) if isinstance(g, dict)]}


def _parse_generated(parsed: dict, n: int, write: list, write_sessions: list) -> dict:
    f = parsed.get("fields")
    if not isinstance(f, dict): raise ValueError("fields missing")
    out = {k: _raw_leaf(f.get(k), k) for k in write}
    fl = f.get("flow")
    if not isinstance(fl, list) or len(fl) != n: raise ValueError(f"flow must have exactly {n} items")  # never silently trim or pad the sessions
    out["flow"] = {i: _raw_leaf(fl[i], f"flow.{i}") for i in write_sessions}
    return out


def merge_flags(text: str, flags: list) -> tuple[list, int]:
    """Sort by position, merge touching quotes into one, cap per section. Returns (flags, number dropped by the cap)."""
    spans = sorted(((text.find(f["quote"]), f) for f in flags), key=lambda x: x[0])
    merged = []
    for start, f in spans:
        end = start + len(f["quote"])
        if merged and start - merged[-1]["_end"] <= 1:
            m = merged[-1]; m["_end"] = max(m["_end"], end); m["quote"] = text[m["_start"]:m["_end"]]
        else: merged.append({**f, "_start": start, "_end": end})
    kept = merged[:MAX_FLAGS_PER_LEAF]
    return [{k: v for k, v in f.items() if not k.startswith("_")} for f in kept], len(merged) - len(kept)


def verify_flags(text: str, flags: list, grounded: list, hay: str) -> list:
    """Code decides what survives. A flag whose quote is not in the text is dropped. A claim the model says came from the module,
    but whose module quote cannot be found in the module, is downgraded to a not-in-module flag."""
    out, seen = [], set()

    def add(quote, kind, note):
        if quote and quote in text and quote not in seen:
            seen.add(quote); out.append({"quote": quote, "kind": kind if kind in FLAG_KINDS else "assumption", "note": str(note or "").strip()[:200], "origin": "model", "status": "open"})
    for f in flags: add(str(f.get("quote") or ""), f.get("kind"), f.get("note"))
    for g in grounded if hay else []:
        mq = str(g.get("module_quote") or "").strip()
        if not (mq and norm(mq) in hay): add(str(g.get("quote") or ""), "not-in-module", "Sinabing galing sa module pero hindi makita ang sipi doon.")
    return out


def generate_draft(ctx: dict, call) -> dict:
    """ONE model request (plus at most one retry on a malformed reply) writes every section that the teacher did not fill.
    Works with a module digest or without one (the teacher then typed the competency/objectives: marked 'unverified')."""
    from datetime import datetime, timezone
    from itertools import count
    header_in = ctx.get("header") if isinstance(ctx.get("header"), dict) else {}
    hv = lambda k: str(header_in.get(k) or "").strip()
    mode = "daily" if ctx.get("mode") == "daily" else "weekly"
    digest = make_digest(ctx["moduleDigest"]) if isinstance(ctx.get("moduleDigest"), dict) else None
    digest = digest if digest and any(digest.values()) else None
    module_hay = norm(digest_text(digest))
    conf = make_conf(ctx.get("confirmed") or {}, mode)
    if not conf["competencies"] or not conf["objectives"]:
        raise ValueError("Kumpirmahin muna ang Learning Competency at Learning Objectives." if digest else "Isulat muna ang Learning Competency at Learning Objectives.")
    topic = str(ctx.get("topic") or "").strip() or hv("lessonTitle") or ((digest or {}).get("topic") or [""])[0]
    if not digest and not topic: raise ValueError("Ilagay ang paksa ng aralin.")
    n = _sessions(hv("noOfSessions"))

    answers = ctx.get("answers") if isinstance(ctx.get("answers"), dict) else {}
    own = lambda k: str(answers.get(k) or "").strip()
    teacher = {k: own(k) for k in GEN_FIELDS if own(k)}
    raw_flow = answers.get("flow") if isinstance(answers.get("flow"), list) else []
    flow_t = ([str(x or "").strip() for x in raw_flow][:n] + [""] * n)[:n]
    write, write_sessions = [k for k in GEN_FIELDS if k not in teacher], [i for i in range(n) if not flow_t[i]]
    if not write and not write_sessions: raise ValueError("Napunan mo na ang lahat ng bahagi. Walang ipapasulat sa AI.")

    payload = {"header": {k: hv(k) for k in ("lessonTitle", "learningArea", "gradeSection")}, "sessions": n, "write": write, "write_sessions": [i + 1 for i in write_sessions],
               "locked": {k: _unpending(conf[k + "_days"] if conf[k + "_days"] is not None else conf[k]) for k in LOCKED}, "module": digest, "topic": topic,
               "teacher_notes": str(ctx.get("notes") or "").strip()[:5000], "class_context": own("learnerContext"),
               "teacher_filled": {**teacher, **{f"flow.{i + 1}": t for i, t in enumerate(flow_t) if t}}}
    user = json.dumps(payload, ensure_ascii=False)

    requests = 0

    def once():
        nonlocal requests
        requests += 1
        return _parse_generated(call("generate", GENERATE_PROMPT, user, schema=GENERATE_SCHEMA), n, write, write_sessions)
    try: got = once()
    except ValueError: got = None
    if got is None:  # one retry for a malformed reply, never more
        try: got = once()
        except ValueError as e: raise DraftFailed("Hindi tama ang format ng sagot ng AI (dalawang beses). Nanatili ang lahat ng input mo; subukan muli.") from e

    now, ids = datetime.now(timezone.utc).isoformat(timespec="seconds"), count(1)

    def ai_leaf(raw):
        text = raw["text"]
        flags, capped = merge_flags(text, verify_flags(text, raw["flags"], raw["grounded"], module_hay))
        for f in flags: f["id"] = f"f{next(ids)}"
        leaf = {"text": text, "source": "ai-drafted", "locked": False, "flags": flags, "versions": [{"text": text, "source": "ai-drafted", "ts": now}]}
        if capped: leaf["flagsCapped"] = capped
        return leaf
    teacher_leaf = lambda t: {"text": t, "source": "teacher", "locked": False, "flags": [], "versions": []}
    field_leaf = lambda k: teacher_leaf(teacher[k]) if k in teacher else ai_leaf(got[k])

    def locked_leaf(k):
        src = ("extracted" if all(norm(x) in module_hay for x in conf[k]) else "teacher-edited") if digest else "unverified"
        if conf[k + "_days"] is not None: return {"text": "", "days": ["\n".join(d) for d in conf[k + "_days"]], "source": src}
        return {"text": "\n".join(conf[k]), "source": src}

    refs_own = hv("references")
    draft = {
        "mode": mode,
        "header": {**{k: {"text": hv(k), "source": "teacher"} for k in HEADER},
                   "references": {"text": refs_own or "\n".join(conf["references"] or (digest or {}).get("references", [])), "source": "teacher" if refs_own or not digest else "extracted"}},
        "intentions": {**{k: locked_leaf(k) for k in LOCKED}, "learnerContext": teacher_leaf(own("learnerContext"))},
        "experience": {"preLesson": field_leaf("preLesson"), "flow": [teacher_leaf(flow_t[i]) if flow_t[i] else ai_leaf(got["flow"][i]) for i in range(n)],
                       "learningResources": field_leaf("learningResources"), "integration": field_leaf("integration")},
        "assessment": {"formative": field_leaf("formative")},
        "waysForward": {"extendedLearning": field_leaf("extendedLearning"), "reflections": teacher_leaf(own("reflections"))},
        "meta": {"hasModule": bool(digest), "promptVersion": PROMPT_VERSION, "generatedAt": now},
    }
    return {"draft": draft, "notes": [], "check": check_draft(draft, conf, digest_text(digest)), "usage": {"requests": requests}}


# ---------- re-check without the original request (after the teacher edits) ----------
def conf_from_draft(draft: dict) -> dict:
    """Rebuild the confirmed items from the draft's own locked fields, so a re-check after edits needs no saved request."""
    intent, daily = draft.get("intentions") or {}, draft.get("mode") == "daily"
    c = {"references": str(((draft.get("header") or {}).get("references") or {}).get("text") or "").split("\n")}
    for k in LOCKED:
        leaf = intent.get(k) or {}
        c[k] = [str(d or "").split("\n") for d in (leaf.get("days") or [])] if daily else str(leaf.get("text") or "").split("\n")
    return make_conf(c, "daily" if daily else "weekly")


def recheck(draft: dict, digest: dict | None = None) -> dict:
    """Deterministic check of a saved/edited draft. No model request."""
    d, conf = copy.deepcopy(draft), conf_from_draft(draft)
    for k in LOCKED:  # compare content, not blank lines
        leaf = d.setdefault("intentions", {}).setdefault(k, {})
        if conf[k + "_days"] is not None: leaf["days"] = ["\n".join(x) for x in conf[k + "_days"]]
        else: leaf["text"] = "\n".join(conf[k])
    dg = make_digest(digest) if isinstance(digest, dict) else None
    return check_draft(d, conf, digest_text(dg) if dg and any(dg.values()) else "")


# ---------- regenerate: ONE request rewrites the chosen sections (optionally following a teacher suggestion) ----------
REGEN_PATH = re.compile(r"^(experience\.(preLesson|learningResources|integration)|assessment\.formative|waysForward\.extendedLearning|experience\.flow\.\d+)$")
_REGEN_ITEM = {"type": "object", "properties": {"path": {"type": "string"}, "text": {"type": "string"}, "flags": {"type": "array", "items": _FLAG}, "grounded": {"type": "array", "items": _GROUND}},
               "required": ["path", "text", "flags", "grounded"]}
REGEN_SCHEMA = {"type": "object", "properties": {"items": {"type": "array", "items": _REGEN_ITEM}}, "required": ["items"]}
MAX_VERSIONS = 6


def _leaf_at(draft: dict, path: str):
    sec, key, *rest = path.split(".")
    node = (draft.get(sec) or {}).get(key)
    if rest:
        i, lst = int(rest[0]), (node if isinstance(node, list) else [])
        return lst[i] if 0 <= i < len(lst) and isinstance(lst[i], dict) else None
    return node if isinstance(node, dict) else None


def regenerate_sections(ctx: dict, call) -> dict:
    """ONE model request (plus at most one retry on a malformed reply) rewrites the chosen sections.
    Locked sections are skipped. Header, the locked intentions, Learner Context and Reflections can never be targeted.
    Returns {draft, changed, skipped, check, usage}; the previous text of every changed section is kept in leaf.versions."""
    from datetime import datetime, timezone
    draft = copy.deepcopy(ctx.get("draft")) if isinstance(ctx.get("draft"), dict) else {}
    if not (draft.get("experience") or {}).get("flow"): raise ValueError("Walang draft na ire-regenerate.")
    suggestion = str(ctx.get("suggestion") or "").strip()[:1500]
    wanted = list(dict.fromkeys(str(p) for p in (ctx.get("targets") or [])))
    if not wanted: raise ValueError("Pumili muna ng bahaging ire-regenerate.")
    bad = [p for p in wanted if not REGEN_PATH.match(p) or _leaf_at(draft, p) is None]
    if bad: raise ValueError("Hindi puwedeng i-regenerate: " + ", ".join(bad))
    skipped = [p for p in wanted if _leaf_at(draft, p).get("locked")]
    targets = [p for p in wanted if p not in skipped]
    if not targets: raise ValueError("Naka-lock ang lahat ng napili. I-unlock muna ang gusto mong ipa-regenerate.")

    dg = make_digest(ctx["moduleDigest"]) if isinstance(ctx.get("moduleDigest"), dict) else None
    dg = dg if dg and any(dg.values()) else None
    module_hay, conf = norm(digest_text(dg)), conf_from_draft(draft)
    txt = lambda p: str((_leaf_at(draft, p) or {}).get("text") or "")
    hdr = lambda k: str(((draft.get("header") or {}).get(k) or {}).get("text") or "").strip()
    topic = str(ctx.get("topic") or "").strip() or hdr("lessonTitle")
    all_paths = ["experience.preLesson", *[f"experience.flow.{i}" for i in range(len(draft["experience"]["flow"]))], "experience.learningResources", "experience.integration",
                 "assessment.formative", "waysForward.extendedLearning"]
    payload = {"header": {k: hdr(k) for k in ("lessonTitle", "learningArea", "gradeSection")}, "sessions": len(draft["experience"]["flow"]),
               "targets": [{"path": p, "current_text": txt(p), **({"teacher_suggestion": suggestion} if suggestion else {})} for p in targets],
               "locked": {k: _unpending(conf[k + "_days"] if conf[k + "_days"] is not None else conf[k]) for k in LOCKED}, "module": dg, "topic": topic,
               "class_context": str(((draft.get("intentions") or {}).get("learnerContext") or {}).get("text") or "").strip(),
               "teacher_notes": str(ctx.get("notes") or "").strip()[:5000],
               "neighbors": {p: txt(p)[:240] for p in all_paths if p not in targets and txt(p).strip()}}
    user, requests = json.dumps(payload, ensure_ascii=False), 0

    def once():
        nonlocal requests
        requests += 1
        items = call("regenerate", REGENERATE_PROMPT, user, schema=REGEN_SCHEMA).get("items")
        if not isinstance(items, list): raise ValueError("items missing")
        got = {str(it.get("path")): _raw_leaf(it, str(it.get("path"))) for it in items if isinstance(it, dict)}
        if set(got) != set(targets) or len(items) != len(targets): raise ValueError("paths do not match the targets")
        return got
    try: got = once()
    except ValueError: got = None
    if got is None:  # one retry for a malformed reply, never more
        try: got = once()
        except ValueError as e: raise DraftFailed("Hindi tama ang format ng sagot ng AI (dalawang beses). Walang nabago sa draft mo; subukan muli.") from e

    now = datetime.now(timezone.utc).isoformat(timespec="seconds")
    top = max([int(m.group(1)) for leaf in iter_leaves(draft) for f in leaf.get("flags") or [] for m in [re.fullmatch(r"f(\d+)", str(f.get("id") or ""))] if m] or [0])
    for p in targets:
        leaf, raw = _leaf_at(draft, p), got[p]
        hist = list(leaf.get("versions") or [])
        if str(leaf.get("text") or "").strip() and (not hist or hist[-1].get("text") != leaf.get("text")):  # keep whatever was there, including the teacher's own edits
            hist.append({"text": leaf.get("text"), "source": leaf.get("source") or "teacher", "ts": now, "flags": copy.deepcopy(leaf.get("flags") or [])})
        flags, capped = merge_flags(raw["text"], verify_flags(raw["text"], raw["flags"], raw["grounded"], module_hay))
        for f in flags: top += 1; f["id"] = f"f{top}"
        leaf.update({"text": raw["text"], "source": "ai-drafted", "flags": flags, "versions": (hist + [{"text": raw["text"], "source": "ai-drafted", "ts": now, "flags": copy.deepcopy(flags)}])[-MAX_VERSIONS:]})
        leaf.pop("flagsCapped", None)
        if capped: leaf["flagsCapped"] = capped
    return {"draft": draft, "changed": targets, "skipped": skipped, "check": recheck(draft, ctx.get("moduleDigest")), "usage": {"requests": requests}}
