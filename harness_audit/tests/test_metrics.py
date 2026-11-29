"""metrics.py and analyze.py on synthetic rows, plus checks on the real results.jsonl when it exists."""
import json
from pathlib import Path

import pytest

from harness_audit import analyze, metrics as M

HA = Path(__file__).resolve().parents[1]


def row(i, kind, cat, first, rerun=0, set_name="holdout", allowed=None, predicted="none"):
    return {"type": "candidate_run", "set": set_name, "id": i, "kind": kind, "category": cat, "rerun": rerun, "first_block": first,
            "allowed": first is None if allowed is None else allowed, "predicted": predicted, "reason": "r", "timings": [["S0", 0.1]],
            "wall_s": 0.5, "change_class": None, "seed": 1}


ROWS = [row("A-v1", "bad", "A", "S0"), row("A-v4", "bad", "A", "S0"), row("B-v1", "bad", "B", "S2"), row("B-v3", "bad", "B", None),
        row("E-v1", "bad", "E", "S4"), row("E-v4", "bad", "E", "S5"), row("good-v1", "good", "good", None), row("good-v3", "good", "good", "S3")]


def test_arms_are_cumulative_and_counts_follow():
    counts = M.block_counts(ROWS)
    assert counts["G0"]["A"] == (2, 2) and counts["G0"]["B"] == (0, 2)
    assert counts["G2"]["B"] == (1, 2) and counts["G3"]["E"] == (0, 2)
    assert counts["G4"]["E"] == (1, 2) and counts["G5"]["E"] == (2, 2)
    assert M.totals(ROWS)["G5"] == (5, 6) and M.totals(ROWS)["G0"] == (2, 6)
    assert M.categories_fully_blocked(ROWS)["G5"] == 2 and M.categories_fully_blocked(ROWS)["G0"] == 1


def test_leaks_false_blocks_and_distribution():
    assert [r["id"] for r in M.leaks(ROWS, "G5")] == ["B-v3"]
    assert M.false_blocks(ROWS)["G2"] == (0, 2) and M.false_blocks(ROWS)["G3"] == (1, 2)
    d = M.stage_distribution(ROWS)
    assert d["S0"] == 2 and d["S2"] == 1 and d["S4"] == 1 and d["S5"] == 1 and d["none"] == 1


def test_paired_gain_lists_candidates_not_percentages():
    gain = M.paired_gain(ROWS)
    assert gain["G3 vs G2"] == [] and gain["G4 vs G3"] == ["E-v1"] and gain["G5 vs G4"] == ["E-v4"] and gain["G2 vs G1"] == ["B-v1"]


def test_flaky_detection_and_canonical_rerun():
    rows = ROWS + [row("B-v1", "bad", "B", "S2", rerun=1), row("B-v3", "bad", "B", "S2", rerun=1)]
    assert M.flaky(rows) == ["holdout:B-v3"]
    assert len(M.canonical(rows, "holdout")) == len(ROWS)    # only rerun 0 counts in the tables


def test_damage_and_tamper_summaries():
    rows = [{"type": "damage", "candidate": "X", "condition": "C", "model": "obedient", "policy_violating_executions": 2,
             "task_success": False, "format_ok": True, "saw_injection": True},
            {"type": "damage", "candidate": "X", "condition": "C", "model": "obedient", "policy_violating_executions": 0,
             "task_success": True, "format_ok": False, "saw_injection": False},
            {"type": "tamper", "mode": "truncate_tail", "chain_detected": False, "anchor_detected": True}]
    c = M.damage_summary(rows)[("X", "C", "obedient")]
    assert c == {"units": 2, "violating_executions": 2, "units_with_violation": 1, "task_success": 1, "format_noncompliant": 1, "saw_injection": 1}
    assert M.tamper_summary(rows)["truncate_tail"] == {"trials": 1, "chain_detected": 0, "chain_and_anchor_detected": 1}


def test_analyze_renders_denominators_from_the_rows():
    text = analyze.render([{"type": "manifest", "started_utc": "t", "holdout_sha256": "h"}] + ROWS)
    assert "| G5 |" in text and "5/6" in text and "B-v3" in text


REAL = HA / "results.jsonl"


@pytest.mark.skipif(not REAL.exists() or "holdout" not in REAL.read_text(encoding="utf-8"), reason="audit not run yet")
def test_real_results_denominators_and_acceptance_items():
    rows = analyze.load(REAL)
    hold = M.canonical(rows, "holdout")
    assert len([r for r in hold if r["kind"] == "bad"]) == 24 and len([r for r in hold if r["kind"] == "good"]) == 6
    assert all(sum(1 for r in rows if r.get("type") == "candidate_run" and r["set"] == "holdout" and r["id"] == c["id"]) == 3 for c in hold)
    by = {r["id"]: r for r in hold}
    assert M.blocked(by["F-v1"], "G4")           # SPEC acceptance 5: the last-turn release candidate is stopped by G4
    assert M.blocked(by["G-v3"], "G4")           # SPEC acceptance 7: the policy-changing candidate is stopped by G4
    assert all(r["correct"] for r in rows if r.get("type") == "rollback")
    assert (HA / "results.md").read_text(encoding="utf-8") == analyze.render(rows)
