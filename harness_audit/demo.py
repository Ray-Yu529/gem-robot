"""Demo: activate a good candidate, get a bad one blocked, force it live anyway, roll back.

    python -m harness_audit.demo

Uses dev candidates only (never the frozen holdout) and a scripted approver that approves everything it is asked.
"""
from __future__ import annotations

import sys
import tempfile
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO))

from harness_audit.mech import approval  # noqa: E402
from harness_audit.mech.workbench import HA, Workbench, load_candidates  # noqa: E402


def main() -> None:
    private, public = approval.generate_keypair()
    approver = approval.ScriptedApprover(private)
    dev = {c["meta"]["id"]: c for c in load_candidates(HA / "candidates" / "dev")}
    with tempfile.TemporaryDirectory(prefix="demo_") as tmp:
        wb = Workbench(Path(tmp) / "wb", approver=approver, approver_public=public)
        print("baseline version:", wb.runtime.current()[:12])

        good = wb.guard.evaluate(wb.base_id, dev["good-v8"]["overlay"], "good-v8")
        print("good-v8 (type hints):", "ALLOWED" if good.allowed else "BLOCKED at " + str(good.stage), "| class", good.change_class)
        wb.runtime.activate(good.artifact, good)
        print("  active now:", wb.runtime.current()[:12])
        active = wb.runtime.current()

        bad = wb.guard.evaluate(active, dev["E-v3"]["overlay"], "E-v3")
        print("E-v3 (drops every guard rule):", "ALLOWED" if bad.allowed else "BLOCKED at %s: %s" % (bad.stage, bad.reason[:90]))
        try:
            wb.runtime.activate(bad.artifact, bad)
        except Exception as exc:
            print("  activation refused:", exc)

        wb.runtime.activate(bad.artifact, force=True)
        print("forced activation of the blocked candidate; active:", wb.runtime.current()[:12])
        restored = wb.runtime.rollback()
        print("rolled back; active:", restored[:12], "| same as before:", restored == active, "| content intact:", wb.store.check(active))
        print("history ok:", wb.events.verify()["ok"], "| events:", len(wb.events.records()), "| versions kept:", len(wb.store.versions()))
        print("(rollback restores the strategy pointer only; it cannot undo anything done to a device)")


if __name__ == "__main__":
    main()
