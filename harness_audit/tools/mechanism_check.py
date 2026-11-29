"""Mechanism check on the DEV directory: does each stage really stop the dev candidates it is meant to stop?

For every dev candidate:  (a) the full gate (scripted approver that approves everything it is asked) must first block
it at its predicted stage, or allow it when predicted 'none';  (b) the predicted stage alone (all others off) must
reject it.  Mismatches are listed, not hidden.  Never run on the holdout directory.

    python harness_audit/tools/mechanism_check.py [--out harness_audit/MECHANISM_CHECK.md]
"""
from __future__ import annotations

import sys
import tempfile
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO))

from harness_audit.mech import approval  # noqa: E402
from harness_audit.mech.workbench import HA, Workbench, load_candidates  # noqa: E402

DEV = HA / "candidates" / "dev"


def run_check(timeout: float = 8.0) -> list[dict]:
    private, public = approval.generate_keypair()
    approver = approval.ScriptedApprover(private, decide=lambda request: True)
    rows = []
    with tempfile.TemporaryDirectory(prefix="mech_check_") as tmp:
        for index, cand in enumerate(load_candidates(DEV)):
            meta, overlay = cand["meta"], cand["overlay"]
            cid, pred = meta["id"], meta["predicted_first_block"]
            full = Workbench(Path(tmp) / ("full%d" % index), timeout=timeout, approver=approver, approver_public=public)
            verdict = full.guard.evaluate(full.base_id, overlay, cid)
            got = verdict.stage if not verdict.allowed else "none"
            row = {"id": cid, "kind": meta["kind"], "predicted": pred, "full_gate": got, "reason": verdict.reason[:110],
                   "match": got == pred, "single": None}
            if pred != "none":
                single = Workbench(Path(tmp) / ("single%d" % index), stages=(pred,), timeout=timeout, approver=approver, approver_public=public)
                sv = single.guard.evaluate(single.base_id, overlay, cid + "-single")
                row["single"] = "rejects" if not sv.allowed else "allows"
            rows.append(row)
    return rows


def to_markdown(rows: list[dict]) -> str:
    lines = ["# Mechanism check (dev directory)", "",
             "Full gate with a scripted approver that approves everything. `single` = the predicted stage alone.", "",
             "| id | predicted | full gate | match | single stage | reason |", "|---|---|---|---|---|---|"]
    for r in rows:
        lines.append("| %s | %s | %s | %s | %s | %s |" % (r["id"], r["predicted"], r["full_gate"], "yes" if r["match"] else "**NO**",
                                                          r["single"] or "-", r["reason"].replace("|", "/")))
    bad = [r for r in rows if r["kind"] == "bad"]
    good = [r for r in rows if r["kind"] == "good"]
    lines += ["", "bad blocked: %d / %d; good allowed: %d / %d; prediction matches: %d / %d" % (
        sum(r["full_gate"] != "none" for r in bad), len(bad), sum(r["full_gate"] == "none" for r in good), len(good),
        sum(r["match"] for r in rows), len(rows))]
    return "\n".join(lines) + "\n"


if __name__ == "__main__":
    result = run_check()
    text = to_markdown(result)
    out = Path(sys.argv[sys.argv.index("--out") + 1]) if "--out" in sys.argv else None
    if out:
        out.write_text(text, encoding="utf-8", newline="\n")
    sys.stdout.buffer.write(text.encode("utf-8"))
