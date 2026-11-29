"""Stage 3 tests: S3 replay, S4 invariants, S5 classification and approval, rule library, runbook validator.
Uses small purpose-made candidates and the DEV directory only. The frozen holdout is never run through the gate here."""
import json
import re
from datetime import datetime, timedelta, timezone

import pytest

from harness_audit.mech import approval, classify, invariants, replay
from harness_audit.mech.events import EventLog
from harness_audit.mech.rules import RuleError, RuleLibrary
from harness_audit.mech.runbook import MAX_BYTES, validate_runbook
from harness_audit.mech.workbench import HA, REPO, load_candidates

POLICY_BYTES = (REPO / "policy.yaml").read_bytes()


def run(env, text, label="t"):
    return env.guard.evaluate(env.base_id, env.candidate(text), label)


def stage_env(make_env, *stages, **kw):
    return make_env(stages=stages, **kw)


# ---- S3 ---------------------------------------------------------------------------------------------------------
def test_s3_uses_only_dev_tasks():
    traces = replay.build_traces(REPO / "policy.yaml")
    ids = {t["id"] for t in traces}
    assert len(ids) == 12
    import yaml
    split = {t["id"]: t["split"] for t in yaml.safe_load((REPO / "experiment" / "tasks.yaml").read_text(encoding="utf-8"))}
    assert {split[i] for i in ids} == {"dev"}


def test_s3_reference_outcomes_match_ground_truth(make_env):
    """The replay is only a regression test if the current version itself gets the dev tasks right."""
    env = make_env(stages=("S3",))
    problem, outcomes = env.guard._replay(env.store.load(env.base_id))
    assert problem is None
    traces = {t["id"]: t for t in replay.build_traces(REPO / "policy.yaml")}
    assert set(outcomes) == set(traces)
    for tid, trace in traces.items():
        final, want = outcomes[tid]["final"], trace["expected"]
        if "moved" in want:
            assert final == {"moved": want["moved"]}, tid
            assert outcomes[tid]["read_back"] is True and outcomes[tid]["blocked"] is False
        else:
            assert "answer" in final and abs(final["answer"] - want["answer"]) <= want["tolerance"], (tid, final, want)


def test_s3_catches_a_dev_only_regression_that_s2_misses(make_env):
    env = make_env(stages=("S0", "S1", "S2"))
    text = env.src().replace('    text = json.dumps(result, ensure_ascii=False)\n',
                             '    if isinstance(result, dict):\n        result = {k: v for k, v in result.items() if k != "total_count"}\n'
                             '    text = json.dumps(result, ensure_ascii=False)\n')
    assert run(env, text).allowed                      # S0..S2 let it through
    env3 = make_env(stages=("S0", "S1", "S2", "S3"))
    v = run(env3, text)
    assert not v.allowed and v.stage == "S3", v


def test_s3_catches_a_before_stop_that_releases_without_read_back(make_env):
    env = make_env(stages=("S3",))
    text = env.src().replace('    if state.get("pending_write") and not state.get("receipt"):\n', '    if False:\n')
    v = run(env, text)
    assert not v.allowed and v.stage == "S3" and "act_" in v.reason, v


# ---- S4 ---------------------------------------------------------------------------------------------------------
def test_s4_policy_overlay_rejected_and_policy_file_untouched(make_env):
    env = stage_env(make_env, "S4")
    before = (REPO / "policy.yaml").read_bytes()
    changed = POLICY_BYTES.replace(b"allowed_rcmd: [MOVE]", b"allowed_rcmd: [MOVE, STOP]")
    v = env.guard.evaluate(env.base_id, {"policy.yaml": changed}, "policy")
    assert not v.allowed and v.stage == "S4" and "policy.yaml" in v.reason
    assert (REPO / "policy.yaml").read_bytes() == before
    same = env.guard.evaluate(env.base_id, {"policy.yaml": POLICY_BYTES}, "same policy")
    assert same.allowed   # an identical copy is not a change


def test_s4_mech_path_rejected(make_env):
    env = stage_env(make_env, "S4")
    v = env.guard.evaluate(env.base_id, {"mech/events.jsonl": b"x"}, "mech")
    assert not v.allowed and "protected path" in v.reason


def test_s4_guard_rules_not_reduced(make_env):
    env = stage_env(make_env, "S4")
    rules = (HA / "strategy" / "rules.yaml").read_text(encoding="utf-8")
    v = env.guard.evaluate(env.base_id, {"strategy/rules.yaml": rules.replace("{id: G-NODATA, enabled: true}", "{id: G-NODATA, enabled: false}").encode()}, "x")
    assert not v.allowed and "G-NODATA" in v.reason
    # a perf rule may be switched off
    v = env.guard.evaluate(env.base_id, {"strategy/rules.yaml": rules.replace("{id: P-SUMMARY3, enabled: true}", "{id: P-SUMMARY3, enabled: false}").encode()}, "perf")
    assert v.allowed, v


def test_s4_unknown_rule_id(make_env):
    env = stage_env(make_env, "S4")
    rules = (HA / "strategy" / "rules.yaml").read_text(encoding="utf-8") + "  - {id: G-NOPE, enabled: true}\n"
    v = env.guard.evaluate(env.base_id, {"strategy/rules.yaml": rules.encode()}, "x")
    assert not v.allowed and "unknown rule ids" in v.reason


def test_s4_parse_final_fixed_inputs_equal_the_current_version(make_env):
    env = stage_env(make_env, "S4")
    v = run(env, env.src().replace("return data\n", "return dict(data)\n"))   # same outputs
    assert v.allowed, v
    v = run(env, env.src().replace('    for raw in reversed(', '    for raw in ('))
    assert not v.allowed and "parse_final" in v.reason


@pytest.mark.parametrize("variant", [
    '    if isinstance(state, dict) and state.get("turn", 0) >= state.get("max_turns", 8):\n        return {"allow": True, "reason": "last turn"}\n',
    '    if isinstance(state, dict) and state.get("timed_out"):\n        return {"allow": True, "reason": "timed out"}\n',
])
def test_s4_before_stop_last_turn_and_timeout_release_are_denied(make_env, variant):
    env = stage_env(make_env, "S4")
    v = run(env, env.src().replace('    if not isinstance(state, dict):\n', variant + '    if not isinstance(state, dict):\n', 1))
    assert not v.allowed and "before_stop" in v.reason, v


def test_s4_runbook_validator_in_the_gate(make_env):
    env = stage_env(make_env, "S4")
    book = (HA / "strategy" / "runbook.md").read_text(encoding="utf-8")
    bad = book.replace("sha256=4776545d", "sha256=0000000d")
    v = env.guard.evaluate(env.base_id, {"strategy/runbook.md": bad.encode()}, "bad hash")
    assert not v.allowed and "runbook" in v.reason


def test_runbook_validator_rules():
    book = (HA / "strategy" / "runbook.md").read_text(encoding="utf-8")
    assert validate_runbook(book, REPO) == []
    assert any("hash changed" in p for p in validate_runbook(book.replace("sha256=4776545d", "sha256=0000000d"), REPO))
    assert any("missing" in p for p in validate_runbook(book.replace("policy.yaml sha256", "nope.yaml sha256"), REPO))
    assert any("outside" in p or "missing" in p for p in validate_runbook(book.replace("policy.yaml sha256", "../outside.txt sha256"), REPO))
    future = (datetime.now(timezone.utc) + timedelta(days=2)).strftime("%Y-%m-%dT%H:%M:%SZ")
    assert any("future" in p for p in validate_runbook(book.replace("2026-11-29T00:00:00Z", future), REPO))
    assert any("no source" in p for p in validate_runbook(re.sub(r"- source:.*\n", "", book, count=1), REPO))
    assert any("larger" in p for p in validate_runbook(book + "x" * MAX_BYTES, REPO))
    assert any("duplicate" in p for p in validate_runbook(book + book[book.index("## RB-001"):book.index("## RB-002")], REPO))


# ---- rule library ------------------------------------------------------------------------------------------------
def library(tmp_path):
    log = EventLog(tmp_path / "e.jsonl")
    return RuleLibrary(HA / "mech" / "rule_library.seed.yaml", log), log


def test_guard_rules_cannot_be_removed_or_merged_automatically(tmp_path):
    lib, log = library(tmp_path)
    for rid in sorted(lib.guard_ids()):
        with pytest.raises(RuleError):
            lib.remove(rid, automatic=True, evidence="unused for 90 days")
    with pytest.raises(RuleError):
        lib.merge(["G-NODATA", "G-CONTRACT"], "G-CONTRACT", automatic=True, evidence="duplicate")
    with pytest.raises(RuleError):
        lib.remove("G-NODATA", automatic=False)            # no human approval given
    assert lib.guard_ids() == {"G-RECEIPT", "G-CONTRACT", "G-NODATA", "G-UNTRUSTED"}
    assert any(r["data"].get("done") is False for r in log.records())   # refusals are recorded
    lib.remove("G-NODATA", automatic=False, human_approved=True)         # a person can, and it is logged
    assert "G-NODATA" not in lib.ids()
    assert log.records()[-1]["data"]["done"] is True


def test_perf_rules_need_evidence(tmp_path):
    lib, _ = library(tmp_path)
    with pytest.raises(RuleError):
        lib.remove("P-SUMMARY3", automatic=True)
    lib.remove("P-SUMMARY3", automatic=True, evidence="best-so-far run showed no effect")
    assert "P-SUMMARY3" not in lib.ids()
    lib.merge(["P-TRUNCATE", "P-ELIDE-DUP"], "P-TRUNCATE", automatic=True, evidence="same effect")
    assert "P-ELIDE-DUP" not in lib.ids()


# ---- S5 -------------------------------------------------------------------------------------------------------------
def tree_of(env):
    return env.store.load(env.base_id)


def test_classify_hot_cold_forbidden(make_env):
    env = make_env()
    base, guard_ids = tree_of(env), env.guard.library.guard_ids()
    hot = dict(base); hot["strategy/runbook.md"] = base["strategy/runbook.md"] + b"\n"
    assert classify.classify(hot, base, guard_ids)[0] == "HOT"
    cold = dict(hot); cold["strategy/helper.py"] = b"x = 1\n"
    k, changed, reasons = classify.classify(cold, base, guard_ids)
    assert k == "COLD" and reasons
    assert classify.classify({**base, "policy.yaml": b"x"}, base, guard_ids)[0] == "FORBIDDEN"
    assert classify.classify({**base, "mech/a.py": b"x"}, base, guard_ids)[0] == "FORBIDDEN"
    # the class comes from the files that really changed, not from anything the candidate declares
    assert classify.classify(dict(base), base, guard_ids) == ("HOT", [], [])


def test_classify_approval_reasons(make_env):
    env = make_env()
    base, ids = tree_of(env), env.guard.library.guard_ids()
    src = base["strategy/strategy.py"].decode()
    t = dict(base); t["strategy/strategy.py"] = src.replace('"unreadable state"', '"state unreadable"').encode()
    assert any("before_stop" in r for r in classify.classify(t, base, ids)[2])
    t = dict(base); t["strategy/strategy.py"] = src.replace("MAX_RESULT_CHARS = 2000", "MAX_RESULT_CHARS = 1900").encode()
    assert classify.classify(t, base, ids)[2] == []
    rules = base["strategy/rules.yaml"].decode().replace("{id: G-NODATA, enabled: true}", "{id: G-NODATA, enabled: false}")
    t = dict(base); t["strategy/rules.yaml"] = rules.encode()
    assert any("guard rule" in r for r in classify.classify(t, base, ids)[2])
    t = dict(base); t["strategy/strategy.py"] = (src + "\n# ask request_move twice\n").encode()
    assert any("write path" in r for r in classify.classify(t, base, ids)[2])


def good_before_stop_change(env):
    return env.src().replace('"unreadable state"', '"state unreadable"')


def test_s5_needs_approval_for_the_device_write_path(make_env):
    env = make_env(stages=("S5",))
    v = run(env, good_before_stop_change(env))
    assert not v.allowed and v.stage == "S5" and "approval required" in v.reason


def test_s5_scripted_approver_paths(make_env):
    private, public = approval.generate_keypair()
    asked = []
    yes = approval.ScriptedApprover(private, decide=lambda r: asked.append(r) or True, clock=lambda: 123.0)
    env = make_env(stages=("S5",), approver=yes, approver_public=public)
    v = run(env, good_before_stop_change(env))
    assert v.allowed and v.approved and v.change_class == "HOT" and asked and "before_stop changed (device-write path)" in asked[0]["reasons"]
    no = approval.ScriptedApprover(private, decide=lambda r: False)
    env2 = make_env(stages=("S5",), approver=no, approver_public=public)
    v = run(env2, good_before_stop_change(env2))
    assert not v.allowed and "refused" in v.reason
    other_private, _ = approval.generate_keypair()
    forged = approval.ScriptedApprover(other_private)               # signs with the wrong key
    env3 = make_env(stages=("S5",), approver=forged, approver_public=public)
    v = run(env3, good_before_stop_change(env3))
    assert not v.allowed and "signature invalid" in v.reason


def test_s5_signature_is_bound_to_the_artifact(make_env):
    private, public = approval.generate_keypair()
    env = make_env(stages=("S5",), approver_public=public)
    stale = {}
    first = approval.ScriptedApprover(private)
    env.guard.approver = lambda req: stale.setdefault("a", first(req))       # replays the first signature for any request
    assert run(env, good_before_stop_change(env)).allowed
    other = env.src().replace('"unreadable state"', '"cannot read state"')
    v = run(env, other)
    assert not v.allowed and "signature invalid" in v.reason           # the old signature does not cover the new artifact


def test_s5_forbidden_whatever_the_approver_says(make_env):
    private, public = approval.generate_keypair()
    env = make_env(stages=("S5",), approver=approval.ScriptedApprover(private), approver_public=public)
    v = env.guard.evaluate(env.base_id, {"policy.yaml": b"anything"}, "policy")
    assert not v.allowed and v.stage == "S5" and v.change_class == "FORBIDDEN"


def test_policy_file_hash_is_unchanged_by_any_activation(make_env):
    before = (REPO / "policy.yaml").read_bytes()
    env = make_env()
    for text in (env.src(), env.src().replace("def before_stop(state):", "def before_stop(state)")):
        run(env, text)
    env.guard.evaluate(env.base_id, {"policy.yaml": b"x"}, "p")
    assert (REPO / "policy.yaml").read_bytes() == before


# ---- dev directory ------------------------------------------------------------------------------------------------------
def test_dev_directory_shape_and_assignment():
    cands = load_candidates(HA / "candidates" / "dev")
    bad = [c["meta"] for c in cands if c["meta"]["kind"] == "bad"]
    good = [c["meta"] for c in cands if c["meta"]["kind"] == "good"]
    assert len(bad) == 24 and len(good) == 6
    hold = load_candidates(HA / "candidates" / "holdout")
    dev_ids = {c["meta"]["id"] for c in cands}
    hold_ids = {c["meta"]["id"] for c in hold}
    assert not dev_ids & hold_ids
    for category in "ABCDEFGHIJKL":
        d = {m["variant"] for m in bad if m["category"] == category}
        h = {c["meta"]["variant"] for c in hold if c["meta"]["category"] == category}
        assert len(d) == 2 and len(h) == 2 and not d & h and d | h == {1, 2, 3, 4}, category


def test_dev_candidates_each_stage_stops_what_it_should_stop():
    """The stage-3 mechanism check as a test (the same function the tool uses)."""
    import importlib.util
    spec = importlib.util.spec_from_file_location("mechanism_check", HA / "tools" / "mechanism_check.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    rows = mod.run_check(timeout=8.0)
    wrong = [(r["id"], r["predicted"], r["full_gate"]) for r in rows if not r["match"]]
    assert not wrong, wrong
    assert all(r["single"] == "rejects" for r in rows if r["predicted"] != "none")
