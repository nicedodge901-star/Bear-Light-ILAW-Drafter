"""Run: python -m pip install pytest httpx  then  python -m pytest -q   (from backend/). No API keys needed: providers are faked."""
import json
import pipeline

MODULE = ("Araling Panlipunan 9 Module. Paikot na Daloy ng Ekonomiya. " * 5 +
          "Learning Competency: Naipapaliwanag ang kahulugan ng paikot na daloy ng ekonomiya. Content Standard: Naipamamalas ang pag-unawa sa paikot na daloy. "
          "Objectives: Natutukoy ang mga sektor sa paikot na daloy. Naiuugnay ang daloy sa pang-araw-araw na buhay. References: Ekonomiks Module 3, DepEd 2026. " * 2)
COMP = "Naipapaliwanag ang kahulugan ng paikot na daloy ng ekonomiya."
STD = "Naipamamalas ang pag-unawa sa paikot na daloy."
OBJ = "Natutukoy ang mga sektor sa paikot na daloy."
OBJ2 = "Naiuugnay ang daloy sa pang-araw-araw na buhay."
CONF = {"competencies": [COMP], "standards": [STD], "objectives": [OBJ], "references": ["Ekonomiks Module 3, DepEd 2026."]}
ANS = {"lessonTitle": "Paikot na Daloy", "learningArea": "AP 9", "teacherName": "G. Cruz", "gradeSection": "9-A", "noOfSessions": "2",
       "preLesson": "balik aral sa kita", "flow": ["session 1 pangkatang gawain", "session 2 pagtalakay"], "formative": "", "learnerContext": "mahilig sila sa group work"}


def fake(extract=None, organize=None, grammar=None):
    def call(task, system, user, schema=None):
        if task == "logic" and "EXTRACT" in system: return extract or {}
        if task == "logic": return organize or {}
        if task == "grammar": return grammar if grammar is not None else {"fields": json.loads(user)}
        raise AssertionError(task)
    return call


def test_extract_drops_quotes_not_in_module():
    out = pipeline.extract_intentions(MODULE, fake(extract={"competencies": [COMP, "Isang competency na gawa-gawa lang ng AI."], "standards": [STD], "objectives": [OBJ]}))
    assert out["competencies"] == [COMP] and out["standards"] == [STD] and out["objectives"] == [OBJ] and out["dropped"] == 1


def test_blank_answer_stays_blank_even_if_ai_fills_it():
    org = {"preLesson": "Balik-aral sa kita ng mga mag-aaral.", "formative": "AI wrote a quiz nobody asked for", "flow": ["Session 1: pangkatang gawain", "Session 2: pagtalakay"]}
    r = pipeline.build_draft(CONF, ANS, MODULE, fake(organize=org))
    assert r["draft"]["assessment"]["formative"]["text"] == ""
    assert any(f["field"] == "assessment.formative" for f in r["check"]["flags"])
    assert r["draft"]["experience"]["preLesson"]["source"] == "ai-organized"


def test_draft_follows_template_sections_and_has_no_invented_fields():
    d = pipeline.build_draft(CONF, ANS, MODULE, fake())["draft"]
    assert list(d) == ["mode", "header", "intentions", "experience", "assessment", "waysForward"]
    assert list(d["header"]) == ["lessonTitle", "learningArea", "teacherName", "gradeSection", "noOfSessions", "references"]
    assert list(d["intentions"]) == ["competencies", "standards", "objectives", "learnerContext"]
    assert list(d["experience"]) == ["preLesson", "flow", "learningResources", "integration"]


def test_ai_added_number_is_rejected_and_teacher_text_kept():
    r = pipeline.build_draft(CONF, ANS, MODULE, fake(organize={"preLesson": "Balik-aral sa kita ng 85 porsyento", "flow": ["a", "b"]}))
    assert r["draft"]["experience"]["preLesson"]["text"] == "balik aral sa kita"
    assert any(n["field"] == "preLesson" for n in r["notes"])


def test_flow_length_mismatch_falls_back_to_teacher():
    r = pipeline.build_draft(CONF, ANS, MODULE, fake(organize={"flow": ["only one"]}))
    assert [x["text"] for x in r["draft"]["experience"]["flow"]] == ANS["flow"]


def test_grammar_cannot_change_content():
    bad = {"fields": {"learnerContext": "mahilig sila sa group work at may 40 na mag-aaral sa klase na ito"}}
    r = pipeline.build_draft(CONF, ANS, MODULE, fake(grammar=bad))
    assert r["draft"]["intentions"]["learnerContext"]["text"] == "mahilig sila sa group work"


def test_locked_fields_are_the_confirmed_text_and_tampering_fails_check():
    d = pipeline.build_draft(CONF, ANS, MODULE, fake())["draft"]
    assert d["intentions"]["competencies"]["text"] == COMP and d["intentions"]["competencies"]["source"] == "extracted"
    d["intentions"]["competencies"]["text"] = "AI rewrote this competency"
    chk = pipeline.check_draft(d, pipeline.make_conf(CONF), MODULE)
    assert chk["status"] == "fail" and any(f["field"] == "intentions.competencies" for f in chk["flags"])


def test_daily_mode_splits_by_day_and_locks_each_day():
    conf = {"competencies": [[COMP], [COMP], [], [], []], "standards": [[STD], [], [], [], []], "objectives": [[OBJ], [OBJ2], [], [], []]}
    r = pipeline.build_draft(conf, ANS, MODULE, fake(), mode="daily")
    c = r["draft"]["intentions"]["competencies"]
    assert r["draft"]["mode"] == "daily" and c["days"] == [COMP, COMP, "", "", ""]
    assert r["draft"]["intentions"]["objectives"]["days"][1] == OBJ2
    assert not any(f["level"] == "fail" and f["field"].startswith("intentions") for f in r["check"]["flags"])
    r["draft"]["intentions"]["objectives"]["days"][1] = "AI changed day 2"
    assert pipeline.check_draft(r["draft"], pipeline.make_conf(conf, "daily"), MODULE)["status"] == "fail"


def test_daily_mode_rejects_flat_lists():
    try: pipeline.build_draft(CONF, ANS, MODULE, fake(), mode="daily"); assert False
    except ValueError: pass


def test_cannot_draft_without_confirmed_competency():
    try: pipeline.build_draft({"competencies": [], "objectives": [OBJ]}, ANS, MODULE, fake()); assert False
    except ValueError: pass


def test_providers_down_still_returns_teacher_text():
    def boom(*a): raise RuntimeError("down")
    r = pipeline.build_draft(CONF, ANS, MODULE, boom)
    assert r["draft"]["experience"]["preLesson"]["text"] == "balik aral sa kita" and len(r["notes"]) == 2


def test_review_unverifiable_quote_is_never_a_hard_fail():
    r = pipeline.build_draft(CONF, ANS, MODULE, fake())["draft"]
    out = pipeline.review_draft(r, lambda t, s, u: {"flags": [{"level": "fail", "field": "x", "quote": "text that is not in the draft", "message": "m"}]})
    assert out["flags"][0]["level"] == "warn" and out["flags"][0]["quote_verified"] is False


def test_endpoints(monkeypatch):
    from fastapi.testclient import TestClient
    import main
    monkeypatch.setattr(main, "call_task", fake(extract={"competencies": [COMP], "objectives": [OBJ]}))
    c = TestClient(main.app)
    assert c.post("/api/extract-intentions", json={"moduleText": MODULE}).json()["competencies"] == [COMP]
    assert c.post("/api/extract-intentions", json={"moduleText": "short"}).status_code == 400
    r = c.post("/api/draft", json={"confirmed": CONF, "answers": ANS, "moduleText": MODULE}).json()
    assert r["check"]["status"] in ("fail", "review", "pass") and "draft" in r
    assert c.post("/api/draft", json={"confirmed": {}, "answers": ANS}).status_code == 400
    assert c.post("/api/check-draft", json={"draft": r["draft"], "confirmed": CONF, "moduleText": MODULE}).json()["flags"] is not None
    daily = {"competencies": [[COMP]] * 5, "standards": [[STD]] * 5, "objectives": [[OBJ]] * 5}
    rd = c.post("/api/draft", json={"confirmed": daily, "answers": ANS, "moduleText": MODULE, "mode": "daily"}).json()
    assert rd["draft"]["mode"] == "daily"
    assert c.post("/api/check-draft", json={"draft": rd["draft"], "confirmed": daily, "mode": "daily", "moduleText": MODULE}).json()["fail"] >= 0


# ---------- generate path (P1-P3): the model is faked, no API keys ----------
import pytest

DIGEST = {"topic": ["Paikot na Daloy"], "competencies": [COMP], "standards": [STD], "objectives": [OBJ, OBJ2], "references": ["Ekonomiks Module 3, DepEd 2026."],
          "content": ["Ang sambahayan at bahay-kalakal ang pangunahing sektor sa paikot na daloy."]}
HDR = {"lessonTitle": "Paikot na Daloy", "learningArea": "AP 9", "teacherName": "G. Cruz", "gradeSection": "9-A", "noOfSessions": "2"}
GCONF = {"competencies": [COMP], "standards": [STD], "objectives": [OBJ], "references": []}


def leaf(text, flags=None, grounded=None): return {"text": text, "flags": flags or [], "grounded": grounded or []}


def good(n=2, **over):
    f = {"preLesson": leaf("Balik-aral sa kita."), "learningResources": leaf("Pisara at tsok."), "integration": leaf("N/A"), "formative": leaf("Sagutan ang tatlong tanong."),
         "extendedLearning": leaf("Magsaliksik sa bahay."), "flow": [leaf(f"Gawain sa sesyon {i + 1}") for i in range(n)]}
    f.update(over)
    return {"fields": f}


class Gen:
    """Fake model for the generate task: returns each reply in turn and counts requests."""
    def __init__(self, *replies): self.replies, self.calls, self.last_user = list(replies), 0, ""
    def __call__(self, task, system, user, schema=None):
        assert task == "generate" and schema is pipeline.GENERATE_SCHEMA
        self.calls += 1; self.last_user = user
        r = self.replies[min(self.calls - 1, len(self.replies) - 1)]
        if isinstance(r, Exception): raise r
        return r


def ctx(**over): return {"header": HDR, "mode": "weekly", "confirmed": GCONF, "moduleDigest": DIGEST, "topic": "", "notes": "", "answers": {}, **over}


def test_generate_with_module_is_one_request_and_builds_leaves():
    g = Gen(good())
    r = pipeline.generate_draft(ctx(), g)
    d = r["draft"]
    assert g.calls == 1 and r["usage"] == {"requests": 1}
    assert d["experience"]["preLesson"]["source"] == "ai-drafted" and d["experience"]["preLesson"]["versions"][0]["text"] == "Balik-aral sa kita."
    assert len(d["experience"]["flow"]) == 2 and d["meta"]["hasModule"] is True
    assert d["intentions"]["competencies"]["text"] == COMP and d["intentions"]["competencies"]["source"] == "extracted"
    assert d["header"]["teacherName"]["source"] == "teacher" and d["header"]["references"]["source"] == "extracted"


def test_generate_without_module_is_one_request_and_competency_is_unverified():
    g = Gen(good())
    r = pipeline.generate_draft(ctx(moduleDigest=None, topic="Paikot na daloy ng ekonomiya"), g)
    assert g.calls == 1 and r["draft"]["meta"]["hasModule"] is False
    assert r["draft"]["intentions"]["competencies"]["source"] == "unverified"
    assert any("na-verify" in f["message"] for f in r["check"]["flags"])
    assert json.loads(g.last_user)["module"] is None


def test_generate_needs_competency_topic_and_session_count():
    for bad in (ctx(confirmed={}), ctx(moduleDigest=None, topic="", header={**HDR, "lessonTitle": ""}), ctx(header={**HDR, "noOfSessions": ""}), ctx(header={**HDR, "noOfSessions": "40"})):
        g = Gen(good())
        with pytest.raises(ValueError): pipeline.generate_draft(bad, g)
        assert g.calls == 0  # a bad input never costs a request


def test_flag_with_quote_not_in_text_is_dropped_and_valid_flag_kept():
    fl = [{"quote": "Pisara", "kind": "resource", "note": "walang binanggit na materyales"}, {"quote": "hindi ito nasa teksto", "kind": "assumption", "note": "x"}]
    d = pipeline.generate_draft(ctx(), Gen(good(learningResources=leaf("Pisara at tsok.", fl))))["draft"]
    flags = d["experience"]["learningResources"]["flags"]
    assert [f["quote"] for f in flags] == ["Pisara"] and flags[0]["status"] == "open" and flags[0]["origin"] == "model" and flags[0]["id"].startswith("f")


def test_unknown_flag_kind_becomes_assumption():
    d = pipeline.generate_draft(ctx(), Gen(good(integration=leaf("Values", [{"quote": "Values", "kind": "made-up", "note": "n"}]))))["draft"]
    assert d["experience"]["integration"]["flags"][0]["kind"] == "assumption"


def test_module_claim_with_missing_module_quote_is_downgraded_to_flag():
    ok = {"quote": "sambahayan at bahay-kalakal", "module_quote": "Ang sambahayan at bahay-kalakal ang pangunahing sektor"}
    bad = {"quote": "tatlong sektor", "module_quote": "Tatlong sektor daw ang sinasabi sa module"}
    d = pipeline.generate_draft(ctx(), Gen(good(preLesson=leaf("Talakayin ang sambahayan at bahay-kalakal at ang tatlong sektor.", grounded=[ok, bad]))))["draft"]
    flags = d["experience"]["preLesson"]["flags"]
    assert [(f["quote"], f["kind"]) for f in flags] == [("tatlong sektor", "not-in-module")]


def test_adjacent_flags_merge_and_flags_are_capped():
    text = "Gamitin ang 2024 datos 85 porsyento ng klase ay masipag at mayroon silang projector"
    fl = [{"quote": "2024", "kind": "unverified-fact", "note": "a"}, {"quote": "datos", "kind": "unverified-fact", "note": "b"}] + \
         [{"quote": q, "kind": "class-context", "note": "c"} for q in ("85 porsyento", "klase", "masipag", "projector", "Gamitin")]
    d = pipeline.generate_draft(ctx(), Gen(good(formative=leaf(text, fl))))["draft"]
    leaf_ = d["assessment"]["formative"]
    assert any(f["quote"] == "2024 datos 85 porsyento" for f in leaf_["flags"])  # touching quotes chain into one flag
    assert len(leaf_["flags"]) == pipeline.MAX_FLAGS_PER_LEAF and leaf_.get("flagsCapped") == 1
    assert all(f["quote"] in text for f in leaf_["flags"])


def test_open_flags_make_status_review_and_accepting_clears_it():
    d = pipeline.generate_draft(ctx(), Gen(good(preLesson=leaf("Balik-aral sa kita.", [{"quote": "kita", "kind": "assumption", "note": "n"}]))))
    assert d["check"]["openFlags"] == 1 and d["check"]["status"] in ("review", "fail")
    draft = d["draft"]; draft["experience"]["preLesson"]["flags"][0]["status"] = "accepted"
    assert pipeline.check_draft(draft, pipeline.make_conf(GCONF), pipeline.digest_text(DIGEST))["openFlags"] == 0


def test_flow_length_mismatch_retries_once_then_fails_cleanly():
    g = Gen(good(n=3))  # model keeps returning 3 sessions for a 2-session lesson
    with pytest.raises(pipeline.DraftFailed): pipeline.generate_draft(ctx(), g)
    assert g.calls == 2  # exactly one retry, never more


def test_malformed_first_reply_is_retried_once_and_then_works():
    g = Gen({"oops": True}, good())
    r = pipeline.generate_draft(ctx(), g)
    assert g.calls == 2 and r["usage"]["requests"] == 2 and len(r["draft"]["experience"]["flow"]) == 2


def test_provider_error_is_not_retried_and_propagates():
    g = Gen(RuntimeError("503"))
    with pytest.raises(RuntimeError): pipeline.generate_draft(ctx(), g)
    assert g.calls == 1


def test_teacher_filled_fields_are_never_overwritten_and_not_requested():
    answers = {"preLesson": "Sariling balik-aral ng guro.", "flow": ["Sesyon 1 ng guro", ""], "learnerContext": "Mahilig sa group work.", "reflections": "Isusulat pagkatapos."}
    g = Gen(good(preLesson=leaf("AI tried to rewrite this"), flow=[leaf("AI tried to rewrite session 1"), leaf("Gawain sa sesyon 2")]))
    d = pipeline.generate_draft(ctx(answers=answers), g)["draft"]
    sent = json.loads(g.last_user)
    assert "preLesson" not in sent["write"] and sent["write_sessions"] == [2] and sent["class_context"] == "Mahilig sa group work."
    assert d["experience"]["preLesson"] == {"text": "Sariling balik-aral ng guro.", "source": "teacher", "locked": False, "flags": [], "versions": []}
    assert [x["text"] for x in d["experience"]["flow"]] == ["Sesyon 1 ng guro", "Gawain sa sesyon 2"] and d["experience"]["flow"][0]["source"] == "teacher"
    assert d["intentions"]["learnerContext"]["source"] == "teacher" and d["waysForward"]["reflections"]["text"] == "Isusulat pagkatapos."


def test_learner_context_and_reflections_are_never_ai_written():
    d = pipeline.generate_draft(ctx(), Gen(good()))["draft"]
    assert d["intentions"]["learnerContext"]["text"] == "" and d["waysForward"]["reflections"]["text"] == ""
    assert d["intentions"]["learnerContext"]["source"] == "teacher"


def test_nothing_to_write_is_rejected_without_a_request():
    full = {"preLesson": "a", "learningResources": "b", "integration": "c", "formative": "d", "extendedLearning": "e", "flow": ["s1", "s2"]}
    g = Gen(good())
    with pytest.raises(ValueError): pipeline.generate_draft(ctx(answers=full), g)
    assert g.calls == 0


def test_ai_drafted_text_in_a_locked_field_fails_the_check():
    d = pipeline.generate_draft(ctx(), Gen(good()))["draft"]
    d["intentions"]["objectives"]["source"] = "ai-drafted"
    assert pipeline.check_draft(d, pipeline.make_conf(GCONF), pipeline.digest_text(DIGEST))["status"] == "fail"


def test_extract_keeps_verified_content_passages():
    out = pipeline.extract_intentions(MODULE, fake(extract={"competencies": [COMP], "content": ["Natutukoy ang mga sektor sa paikot na daloy.", "Gawa-gawa lang ito ng AI."]}))
    assert out["content"] == ["Natutukoy ang mga sektor sa paikot na daloy."] and out["dropped"] == 1


def test_generate_endpoint(monkeypatch):
    from fastapi.testclient import TestClient
    import main
    g = Gen(good())
    monkeypatch.setattr(main, "call_task", g); monkeypatch.setattr(main, "active_provider", lambda: "gemini")
    c = TestClient(main.app)
    r = c.post("/api/generate-draft", json={"header": HDR, "confirmed": GCONF, "moduleDigest": DIGEST}).json()
    assert set(r) == {"draft", "notes", "check", "usage"} and r["usage"]["requests"] == 1
    assert c.post("/api/generate-draft", json={"header": HDR, "confirmed": {}}).status_code == 400
    monkeypatch.setattr(main, "call_task", Gen(good(n=5)))
    assert c.post("/api/generate-draft", json={"header": HDR, "confirmed": GCONF, "moduleDigest": DIGEST}).status_code == 502
    monkeypatch.setattr(main, "active_provider", lambda: None)
    assert c.post("/api/generate-draft", json={"header": HDR, "confirmed": GCONF}).status_code == 503


# ---------- regenerate, re-check, quick-generate honesty, 429 handling ----------
import copy


class RGen:
    """Fake model for the regenerate task: returns each reply in turn and counts requests."""
    def __init__(self, *replies): self.replies, self.calls, self.last_user = list(replies), 0, ""
    def __call__(self, task, system, user, schema=None):
        assert task == "regenerate" and schema is pipeline.REGEN_SCHEMA
        self.calls += 1; self.last_user = user
        r = self.replies[min(self.calls - 1, len(self.replies) - 1)]
        if isinstance(r, Exception): raise r
        return r


def items(*pairs): return {"items": [{"path": p, "text": t, "flags": f, "grounded": []} for p, t, f in pairs]}


def fresh(n=2): return pipeline.generate_draft(ctx(header={**HDR, "noOfSessions": str(n)}), Gen(good(n=n)))["draft"]


def rctx(draft, targets, **over): return {"draft": draft, "targets": targets, "suggestion": "", "moduleDigest": DIGEST, **over}


def test_regenerate_rewrites_only_the_targets_in_one_request_and_keeps_history():
    d = fresh(); before = copy.deepcopy(d)
    g = RGen(items(("experience.preLesson", "Bagong balik-aral gamit ang laro.", []), ("experience.flow.1", "Bagong gawain sa sesyon 2.", [])))
    r = pipeline.regenerate_sections(rctx(d, ["experience.preLesson", "experience.flow.1"], suggestion="mas hands-on"), g)
    nd = r["draft"]
    assert g.calls == 1 and r["usage"] == {"requests": 1} and r["changed"] == ["experience.preLesson", "experience.flow.1"] and r["skipped"] == []
    assert nd["experience"]["preLesson"]["text"] == "Bagong balik-aral gamit ang laro." and nd["experience"]["flow"][1]["text"] == "Bagong gawain sa sesyon 2."
    assert nd["experience"]["flow"][0] == before["experience"]["flow"][0] and nd["assessment"] == before["assessment"] and nd["intentions"] == before["intentions"] and nd["header"] == before["header"]
    assert d == before  # the caller's draft is never mutated
    assert [v["text"] for v in nd["experience"]["preLesson"]["versions"]] == ["Balik-aral sa kita.", "Bagong balik-aral gamit ang laro."]
    assert json.loads(g.last_user)["targets"][0]["teacher_suggestion"] == "mas hands-on"


def test_regenerate_keeps_the_teachers_own_edit_in_history():
    d = fresh(); d["experience"]["preLesson"].update({"text": "Sarili kong balik-aral.", "source": "teacher-edited"})
    r = pipeline.regenerate_sections(rctx(d, ["experience.preLesson"]), RGen(items(("experience.preLesson", "Bago ito.", []))))
    v = r["draft"]["experience"]["preLesson"]["versions"]
    assert [x["text"] for x in v] == ["Balik-aral sa kita.", "Sarili kong balik-aral.", "Bago ito."] and v[1]["source"] == "teacher-edited"


def test_regenerate_skips_locked_sections_and_rejects_forbidden_paths():
    d = fresh(); d["experience"]["preLesson"]["locked"] = True
    g = RGen(items(("experience.integration", "Ugnay sa EPP.", [])))
    r = pipeline.regenerate_sections(rctx(d, ["experience.preLesson", "experience.integration"]), g)
    assert r["skipped"] == ["experience.preLesson"] and r["changed"] == ["experience.integration"] and r["draft"]["experience"]["preLesson"]["text"] == "Balik-aral sa kita."
    with pytest.raises(ValueError): pipeline.regenerate_sections(rctx(d, ["experience.preLesson"]), RGen())          # everything locked
    for bad in ("intentions.competencies", "intentions.learnerContext", "waysForward.reflections", "header.teacherName", "experience.flow.9", "experience.flow"):
        g2 = RGen()
        with pytest.raises(ValueError): pipeline.regenerate_sections(rctx(fresh(), [bad]), g2)
        assert g2.calls == 0  # rejected before any request
    with pytest.raises(ValueError): pipeline.regenerate_sections(rctx(fresh(), []), RGen())


def test_regenerate_malformed_reply_retries_once_then_leaves_the_draft_untouched():
    d = fresh(); before = copy.deepcopy(d)
    g = RGen(items(("experience.formative", "mali ang path", [])), items(("assessment.formative", "string", [])))   # wrong path, then a placeholder text
    with pytest.raises(pipeline.DraftFailed): pipeline.regenerate_sections(rctx(d, ["assessment.formative"]), g)
    assert g.calls == 2 and d == before
    g = RGen(items(("assessment.formative", "Maikling pagsusulit.", [])))
    g2 = RGen({"nope": 1}, items(("assessment.formative", "Maikling pagsusulit.", [])))
    assert pipeline.regenerate_sections(rctx(d, ["assessment.formative"]), g2)["usage"]["requests"] == 2


def test_regenerate_flags_are_verified_and_ids_do_not_collide():
    d = pipeline.generate_draft(ctx(), Gen(good(preLesson=leaf("Gamitin ang pahina 45.", [{"quote": "pahina 45", "kind": "resource", "note": "hindi nasa input"}]))))["draft"]
    old = d["experience"]["preLesson"]["flags"][0]["id"]
    flags = [{"quote": "Dr. Santos", "kind": "unverified-fact", "note": "pangalan"}, {"quote": "wala sa teksto", "kind": "assumption", "note": "x"}]
    r = pipeline.regenerate_sections(rctx(d, ["experience.learningResources"]), RGen(items(("experience.learningResources", "Aklat ni Dr. Santos.", flags))))
    new = r["draft"]["experience"]["learningResources"]["flags"]
    assert [f["quote"] for f in new] == ["Dr. Santos"] and new[0]["origin"] == "model" and new[0]["id"] != old
    assert r["draft"]["experience"]["preLesson"]["flags"][0]["id"] == old
    assert r["check"]["openFlags"] == 2


def test_regenerate_never_shows_the_model_a_placeholder_competency():
    d = fresh(); d["intentions"]["competencies"]["text"] = pipeline.NEEDS_INPUT + "Learning Competency.]"
    g = RGen(items(("experience.preLesson", "Bagong balik-aral.", [])))
    pipeline.regenerate_sections(rctx(d, ["experience.preLesson"]), g)
    assert json.loads(g.last_user)["locked"]["competencies"] == []


def test_recheck_needs_no_saved_request_and_tracks_edits():
    d = fresh()
    c = pipeline.recheck(d, DIGEST)
    assert c["openFlags"] == 0 and not any("Nabago" in f["message"] for f in c["flags"])
    d["header"]["teacherName"]["text"] = ""
    assert pipeline.recheck(d, DIGEST)["status"] == "fail"
    d["header"]["teacherName"]["text"] = "G. Cruz"
    d["experience"]["flow"][0]["flags"] = [{"quote": "sesyon", "kind": "assumption", "note": "", "status": "open", "id": "f1"}]
    assert pipeline.recheck(d, DIGEST)["openFlags"] == 1
    d["experience"]["flow"][0]["flags"][0]["status"] = "accepted"
    assert pipeline.recheck(d, DIGEST)["openFlags"] == 0


def test_recheck_ignores_blank_lines_in_edited_competencies_and_works_for_daily():
    d = fresh(); d["intentions"]["competencies"].update({"text": COMP + "\n\n" + STD, "source": "unverified"})
    assert not any("Nabago" in f["message"] for f in pipeline.recheck(d, None)["flags"])
    daily = pipeline.generate_draft(ctx(mode="daily", confirmed={"competencies": [[COMP], [], [], [], []], "standards": [[STD], [], [], [], []], "objectives": [[OBJ], [], [], [], []], "references": []}), Gen(good()))["draft"]
    assert not any("Nabago" in f["message"] for f in pipeline.recheck(daily, DIGEST)["flags"])


def test_placeholder_competency_fails_the_check_until_the_teacher_writes_one():
    conf = pipeline.NEEDS_INPUT + "Learning Competency mula sa MATATAG curriculum guide.]"
    g = Gen(good())
    d = pipeline.generate_draft(ctx(moduleDigest=None, topic="Paikot na Daloy", confirmed={"competencies": [conf], "objectives": [pipeline.NEEDS_INPUT + "Learning Objectives.]"], "standards": []}), g)
    assert json.loads(g.last_user)["locked"] == {"competencies": [], "standards": [], "objectives": []}      # the model never sees the placeholder
    assert d["check"]["status"] == "fail" and any("Placeholder" in f["message"] for f in d["check"]["flags"])
    dr = d["draft"]; dr["intentions"]["competencies"]["text"] = COMP; dr["intentions"]["objectives"]["text"] = OBJ
    rc = pipeline.recheck(dr, None)
    assert not any("Placeholder" in f["message"] for f in rc["flags"])


def client(monkeypatch, call, provider="gemini"):
    from fastapi.testclient import TestClient
    import main
    monkeypatch.setattr(main, "call_task", call); monkeypatch.setattr(main, "active_provider", lambda: provider)
    return TestClient(main.app)


def test_quick_generate_never_invents_header_values_or_a_competency(monkeypatch):
    g = Gen(good())
    c = client(monkeypatch, g)
    r = c.post("/api/quick-generate", json={"header": {"noOfSessions": "2"}, "topic": "Paikot na Daloy ng Ekonomiya"}).json()
    d = r["draft"]
    assert g.calls == 1 and d["header"]["teacherName"]["text"] == "" and d["header"]["learningArea"]["text"] == "" and d["header"]["gradeSection"]["text"] == ""
    assert d["header"]["lessonTitle"]["text"] == "Paikot na Daloy ng Ekonomiya"          # the teacher's own topic is fine
    assert d["intentions"]["competencies"]["text"].startswith(pipeline.NEEDS_INPUT) and d["intentions"]["competencies"]["source"] == "unverified"
    assert r["check"]["status"] == "fail" and not d["meta"]["hasModule"]
    typed = c.post("/api/quick-generate", json={"header": {"noOfSessions": "2"}, "topic": "x", "confirmed": {"competencies": [COMP], "objectives": [OBJ]}}).json()["draft"]
    assert typed["intentions"]["competencies"]["text"] == COMP and typed["intentions"]["objectives"]["text"] == OBJ


def test_quick_generate_respects_unchecking_everything_and_does_not_refill_from_the_module(monkeypatch):
    g = Gen(good()); c = client(monkeypatch, g)
    unchecked = {"competencies": [], "standards": [], "objectives": [], "references": []}
    r = c.post("/api/quick-generate", json={"header": HDR, "moduleDigest": DIGEST, "confirmed": unchecked})
    assert r.status_code == 400 and g.calls == 0
    ok = c.post("/api/quick-generate", json={"header": HDR, "moduleDigest": DIGEST}).json()          # nothing sent at all: defaults to the verified quotes
    assert ok["draft"]["intentions"]["competencies"]["text"] == COMP and ok["draft"]["intentions"]["competencies"]["source"] == "extracted"


def test_regenerate_and_check_endpoints(monkeypatch):
    d = fresh(); g = RGen(items(("experience.preLesson", "Bagong balik-aral.", [])))
    c = client(monkeypatch, g)
    r = c.post("/api/regenerate", json={"draft": d, "targets": ["experience.preLesson"], "moduleDigest": DIGEST}).json()
    assert set(r) == {"draft", "changed", "skipped", "check", "usage"} and r["draft"]["experience"]["preLesson"]["text"] == "Bagong balik-aral."
    assert c.post("/api/regenerate", json={"draft": d, "targets": ["header.teacherName"]}).status_code == 400
    assert c.post("/api/check-draft", json={"draft": r["draft"], "moduleDigest": DIGEST}).json()["status"] in ("pass", "review", "fail")
    import main
    monkeypatch.setattr(main, "active_provider", lambda: None)
    assert c.post("/api/regenerate", json={"draft": d, "targets": ["experience.preLesson"]}).status_code == 503


def test_rate_limit_returns_429_with_wait_time_and_makes_no_request_while_cooling_down(monkeypatch):
    import main, time
    real_call_task = main.call_task
    c = client(monkeypatch, Gen(RuntimeError("429 RESOURCE_EXHAUSTED quota")))
    monkeypatch.setitem(main.cooldown_until, "gemini", time.time() + 42)
    r = c.post("/api/quick-generate", json={"header": HDR, "moduleDigest": DIGEST, "confirmed": GCONF})
    assert r.status_code == 429 and 30 <= r.json()["retryAfter"] <= 42 and r.headers["retry-after"] == str(r.json()["retryAfter"]) and "input" in r.json()["error"]
    # the real call_task refuses to send anything while a rate-limit cooldown is active
    monkeypatch.setattr(main, "active_provider", lambda: "gemini"); monkeypatch.setitem(main.STATS["gemini"], "last_error_kind", "rate_limited")
    sent = []; monkeypatch.setattr(main, "call_provider", lambda *a, **k: sent.append(1) or ({}, 0))
    with pytest.raises(main.RateLimited): real_call_task("generate", "s", "u")
    assert sent == []
