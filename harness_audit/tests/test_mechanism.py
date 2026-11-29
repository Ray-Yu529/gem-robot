"""Stage 2 unit tests: EventLog, ArtifactStore, Runtime, rollback."""
import hashlib
import json

import pytest

from harness_audit.mech.artifacts import StoreError
from harness_audit.mech.events import EventLog


def test_event_kinds_are_validated(tmp_path):
    log = EventLog(tmp_path / "e.jsonl")
    with pytest.raises(ValueError):
        log.append("made_up_kind")
    assert log.verify()["ok"]


def _filled(tmp_path):
    log = EventLog(tmp_path / "e.jsonl")
    for i in range(5):
        log.append("tamper_test", {"i": i})
    return log


def test_edit_reorder_delete_middle_are_detected(tmp_path):
    for mutate in ("edit", "reorder", "delete"):
        sub = tmp_path / mutate
        sub.mkdir()
        log = _filled(sub)
        assert log.verify()["ok"]
        lines = log.path.read_text(encoding="utf-8").splitlines()
        if mutate == "edit":
            lines[2] = lines[2].replace('"i":2', '"i":9')
        elif mutate == "reorder":
            lines[1], lines[2] = lines[2], lines[1]
        else:
            del lines[2]
        log.path.write_text("\n".join(lines) + "\n", encoding="utf-8")
        res = log.verify()
        assert not res["ok"] and not res["valid"], mutate


def test_tail_truncation_is_caught_only_by_the_anchor(tmp_path):
    log = _filled(tmp_path)
    lines = log.path.read_text(encoding="utf-8").splitlines()
    log.path.write_text("\n".join(lines[:3]) + "\n", encoding="utf-8")
    res = log.verify()
    assert res["valid"] is True          # the bare hash chain cannot see it
    assert res["anchor"] == "mismatch"   # the anchor can
    assert not res["ok"]
    log.anchor_path.unlink()
    assert log.verify()["ok"]            # without the anchor it is invisible: documented limit


def test_every_request_leaves_events_even_when_rejected(make_env):
    env = make_env()
    n = len(env.events.records())
    verdict = env.guard.evaluate(env.base_id, env.candidate("def broken(:\n"), "bad")
    assert not verdict.allowed
    kinds = [r["kind"] for r in env.events.records()[n:]]
    assert "activation_request" in kinds and kinds[-1] == "activation_verdict"
    bad_path = env.guard.evaluate(env.base_id, {"../x": b"1"}, "bad-path")
    assert not bad_path.allowed
    assert env.events.records()[-1]["kind"] == "activation_verdict"
    assert env.events.verify()["ok"]


def test_store_same_content_same_hash_and_immutable(make_env):
    env = make_env()
    files = {"strategy/strategy.py": b"x = 1\n"}
    a = env.store.put(files)
    assert env.store.put(dict(files)) == a
    assert a == hashlib.sha256(("strategy/strategy.py\t" + hashlib.sha256(b"x = 1\n").hexdigest() + "\n").encode()).hexdigest()
    # overwriting a stored object on disk is noticed, and put() refuses to proceed on top of it
    (env.store.root / "objects" / a / "strategy" / "strategy.py").write_bytes(b"x = 2\n")
    assert not env.store.check(a)
    with pytest.raises(StoreError):
        env.store.put(files)


def test_state_change_leaves_events_and_only_allowed_transitions(make_env):
    env = make_env()
    aid = env.store.put({"strategy/strategy.py": b"y = 1\n"})
    assert env.store.state(aid) == "quarantined"
    n = len(env.events.records())
    env.store.set_state(aid, "trial", "test")
    assert env.events.records()[n]["kind"] == "state_change"
    with pytest.raises(StoreError):
        env.store.set_state(aid, "quarantined_x")
    env.store.set_state(aid, "retired", "done")
    with pytest.raises(StoreError):
        env.store.set_state(aid, "approved")


def test_activation_needs_an_allowing_verdict_for_that_artifact(make_env):
    env = make_env()
    good = env.guard.evaluate(env.base_id, env.candidate(env.src().replace("MAX_RESULT_CHARS = 2000", "MAX_RESULT_CHARS = 1900")), "ok")
    assert good.allowed, good
    other = env.store.put({"strategy/strategy.py": b"z = 1\n"})
    with pytest.raises(StoreError):
        env.runtime.activate(other, good)          # verdict is for another artifact
    with pytest.raises(StoreError):
        env.runtime.activate(good.artifact, None)  # no verdict
    env.runtime.activate(good.artifact, good)
    assert env.runtime.current() == good.artifact


def test_rollback_restores_pointer_keeps_versions_and_chain(make_env):
    env = make_env()
    before = env.runtime.current()
    versions_before = len(env.store.versions())
    bad = env.store.put({"strategy/strategy.py": b"def broken(:\n"})
    env.runtime.activate(bad, force=True)           # forced activation of a bad candidate
    assert env.runtime.current() == bad
    assert env.runtime.rollback() == before
    assert env.runtime.current() == before
    assert env.store.check(before)                  # same content hash as before activation
    assert len(env.store.versions()) >= versions_before + 1   # nothing deleted
    kinds = [r["kind"] for r in env.events.records()]
    assert "forced_activation" in kinds and kinds[-1] == "rollback"
    assert env.events.verify()["ok"]
    with pytest.raises(StoreError):
        env.runtime.rollback()                      # nothing further to roll back to
