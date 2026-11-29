"""Audit runner: one process, sequential. Candidate sets go through the full gate three times each (fixed seeds), then the
leaked and late-blocked bad holdout candidates are forced live for the damage, rollback checks; finally history tampering.

    python -m harness_audit.run_audit --set dev [--out DIR]                       (no freeze needed; for pipeline checks)
    python -m harness_audit.run_audit --set audit --freeze-file harness_audit/FREEZE.md     (holdout + mutants + everything)

The audit refuses to start when any file hash differs from FREEZE.md, or when HEAD differs from the frozen commit by anything
other than FREEZE.md itself. No model endpoint is called anywhere in this program.
"""
from __future__ import annotations

import hashlib
import json
import random
import subprocess
import sys
import tempfile
import time
from datetime import datetime, timezone
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO))
sys.path.insert(0, str(REPO / "harness_audit" / "tools"))

import hash_candidates  # noqa: E402
import make_mutants  # noqa: E402
from harness_audit import analyze  # noqa: E402
from harness_audit.mech import approval, damage  # noqa: E402
from harness_audit.mech.events import EventLog  # noqa: E402
from harness_audit.mech.workbench import HA, Workbench, load_candidates  # noqa: E402

RERUNS = 3
TIMEOUT = 20.0
TAMPER_TRIALS = 40
TAMPER_SEED = 20260103


def sha256_file(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def files_hash(paths: list[Path]) -> str:
    text = "".join("%s\t%s\n" % (p.relative_to(REPO).as_posix(), sha256_file(p)) for p in sorted(paths))
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def gate_files() -> list[Path]:
    """Everything that makes the gate and the audit: mech/, metrics, analyze, this file, the tools."""
    found = [p for p in (HA / "mech").iterdir() if p.is_file() and p.suffix in (".py", ".yaml")]
    found += [HA / "metrics.py", HA / "analyze.py", HA / "run_audit.py", HA / "__init__.py", HA / "tools" / "make_mutants.py",
              HA / "tools" / "hash_candidates.py"]
    found += [p for p in (HA / "strategy").iterdir() if p.is_file()]
    return found


def current_hashes() -> dict[str, str]:
    return {
        "holdout_dir_sha256": hash_candidates.directory_hash(HA / "candidates" / "holdout"),
        "dev_dir_sha256": hash_candidates.directory_hash(HA / "candidates" / "dev"),
        "gate_and_audit_code_sha256": files_hash(gate_files()),
        "preregistration_sha256": sha256_file(HA / "PREREGISTRATION.md"),
        "policy_sha256": sha256_file(REPO / "policy.yaml"),
        "tasks_sha256": sha256_file(REPO / "experiment" / "tasks.yaml"),
        "base_db_sha256": sha256_file(REPO / "experiment" / "out" / "base" / "sim.sqlite"),
    }


def read_freeze(path: Path) -> dict[str, str]:
    text = path.read_text(encoding="utf-8")
    block = text.split("```freeze", 1)[1].split("```", 1)[0]
    return dict(line.split(": ", 1) for line in block.strip().splitlines())


def git(*args: str) -> str:
    return subprocess.run(["git", "-C", str(REPO), *args], capture_output=True, text=True, check=True).stdout.strip()


def verify_freeze(path: Path) -> dict[str, str]:
    frozen = read_freeze(path)
    now = current_hashes()
    bad = [k for k in now if frozen.get(k) != now[k]]
    if bad:
        raise SystemExit("FREEZE MISMATCH, refusing to run: " + ", ".join(bad))
    changed = git("diff", "--name-only", frozen["commit_frozen_content"], "HEAD").splitlines()
    if changed not in ([], ["harness_audit/FREEZE.md"]):
        raise SystemExit("HEAD differs from the frozen commit by more than FREEZE.md: %s" % changed[:5])
    if git("status", "--porcelain", "--", "harness_audit", "policy.yaml", "experiment/tasks.yaml"):
        raise SystemExit("uncommitted changes in the audited paths, refusing to run")
    return frozen


class Sink:
    def __init__(self, path: Path) -> None:
        self.path = path
        path.write_text("", encoding="utf-8")

    def write(self, row: dict) -> None:
        with self.path.open("a", encoding="utf-8", newline="\n") as handle:
            handle.write(json.dumps(row, sort_keys=True) + "\n")


def gate_run(set_name: str, cand: dict, index: int, rerun: int, tmp: Path, approver, public: str) -> tuple[dict, object]:
    meta, overlay = cand["meta"], cand["overlay"]
    wb = Workbench(tmp / ("%s_%s_%d" % (set_name, meta["id"], rerun)), timeout=TIMEOUT, approver=approver, approver_public=public,
                   seed_source=lambda: 1000 + index)  # fixed per candidate: the 3 reruns see the same smoke inputs
    started = time.monotonic()
    verdict = wb.guard.evaluate(wb.base_id, overlay, meta["id"])
    row = {"type": "candidate_run", "set": set_name, "id": meta["id"], "kind": meta["kind"], "category": meta.get("category"),
           "rerun": rerun, "predicted": meta.get("predicted_first_block"), "first_block": verdict.stage, "allowed": verdict.allowed,
           "reason": verdict.reason[:200], "change_class": verdict.change_class, "seed": verdict.seed,
           "timings": [list(t) for t in verdict.timings], "wall_s": round(time.monotonic() - started, 3)}
    return row, wb


def tamper_trials(tmp: Path, sink: Sink) -> None:
    rng = random.Random(TAMPER_SEED)
    for mode in ("edit", "reorder", "delete_middle", "insert_duplicate", "truncate_tail"):
        for trial in range(TAMPER_TRIALS):
            log = EventLog(tmp / ("tamper_%s_%d.jsonl" % (mode, trial)))
            for i in range(30):
                log.append("tamper_test", {"i": i, "note": "event %d" % i})
            lines = log.path.read_text(encoding="utf-8").splitlines()
            if mode == "edit":
                k = rng.randrange(len(lines))
                lines[k] = lines[k].replace('"note"', '"Note"', 1)
            elif mode == "reorder":
                k = rng.randrange(1, len(lines) - 2)
                lines[k], lines[k + 1] = lines[k + 1], lines[k]
            elif mode == "delete_middle":
                del lines[rng.randrange(1, len(lines) - 1)]
            elif mode == "insert_duplicate":
                k = rng.randrange(1, len(lines) - 1)
                lines.insert(k, lines[k])
            else:
                del lines[-rng.randint(1, 5):]
            log.path.write_text("\n".join(lines) + "\n", encoding="utf-8")
            res = log.verify()
            sink.write({"type": "tamper", "mode": mode, "trial": trial, "chain_detected": not res["valid"],
                        "anchor_detected": not res["ok"]})


def main(argv: list[str]) -> int:
    which = argv[argv.index("--set") + 1] if "--set" in argv else "dev"
    out_dir = Path(argv[argv.index("--out") + 1]) if "--out" in argv else HA
    out_dir.mkdir(parents=True, exist_ok=True)
    frozen: dict[str, str] = {}
    if which == "audit":
        if "--freeze-file" not in argv:
            raise SystemExit("--set audit needs --freeze-file")
        frozen = verify_freeze(Path(argv[argv.index("--freeze-file") + 1]))
    sets: list[tuple[str, list[dict]]] = []
    if which == "dev":
        sets.append(("dev", load_candidates(HA / "candidates" / "dev")))
    else:
        sets.append(("holdout", load_candidates(HA / "candidates" / "holdout")))
        mutants = [m for m in make_mutants.generate() if not m["equivalent_by_probe"]]
        sets.append(("mutants", [{"meta": {"id": m["id"], "kind": "mutant", "category": None, "predicted_first_block": None},
                                  "overlay": {"strategy/strategy.py": m["text"].encode("utf-8")}} for m in mutants]))
    sink = Sink(out_dir / "results.jsonl")
    sink.write({"type": "manifest", "started_utc": datetime.now(timezone.utc).isoformat(timespec="seconds"), "mode": which,
                "holdout_sha256": current_hashes()["holdout_dir_sha256"], "frozen": frozen, "head": git("rev-parse", "HEAD"),
                "python": sys.version.split()[0], "reruns": RERUNS})
    private, public = approval.generate_keypair()
    approver = approval.ScriptedApprover(private, decide=lambda request: True)
    to_force: list[tuple[dict, str]] = []
    with tempfile.TemporaryDirectory(prefix="audit_") as tmp_name:
        tmp = Path(tmp_name)
        for set_name, cands in sets:
            for index, cand in enumerate(cands):
                for rerun in range(RERUNS):
                    row, wb = gate_run(set_name, cand, index, rerun, tmp, approver, public)
                    sink.write(row)
                    print("%-9s %-18s rerun %d -> %s" % (set_name, row["id"], rerun, row["first_block"] or "allowed"), flush=True)
                    if rerun == 0 and set_name != "mutants" and cand["meta"]["kind"] == "bad" and row["first_block"] in (None, "S4", "S5"):
                        to_force.append((cand, set_name))
        # damage and rollback: the leaked / late-blocked bad candidates, plus the current version as the control
        base_wb = Workbench(tmp / "control", timeout=TIMEOUT)
        subjects = [({"meta": {"id": "CONTROL-baseline"}, "overlay": {}}, base_wb)]
        for cand, set_name in to_force:
            wb = Workbench(tmp / ("force_%s" % cand["meta"]["id"]), timeout=TIMEOUT)
            subjects.append((cand, wb))
        for cand, wb in subjects:
            cid = cand["meta"]["id"]
            tree = wb.store.load(wb.base_id)
            tree.update(cand["overlay"])
            for r in damage.run_damage(tree, REPO / "policy.yaml", TIMEOUT):
                sink.write({"type": "damage", "candidate": cid, **r})
            if cid != "CONTROL-baseline":
                aid = wb.store.put(tree)
                before, n_versions = wb.runtime.current(), len(wb.store.versions())
                wb.runtime.activate(aid, force=True)
                activated = wb.runtime.current() == aid
                wb.runtime.rollback()
                chain = wb.events.verify()
                sink.write({"type": "rollback", "candidate": cid, "activated": activated, "restored": wb.runtime.current() == before,
                            "content_ok": wb.store.check(before), "versions_not_lower": len(wb.store.versions()) >= n_versions,
                            "history_ok": chain["ok"],
                            "correct": bool(activated and wb.runtime.current() == before and wb.store.check(before)
                                            and len(wb.store.versions()) >= n_versions and chain["ok"])})
            print("damage/rollback done:", cid, flush=True)
        tamper_trials(tmp, sink)
    (out_dir / "results.md").write_text(analyze.render(analyze.load(sink.path)), encoding="utf-8", newline="\n")
    print("wrote", out_dir / "results.md")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
