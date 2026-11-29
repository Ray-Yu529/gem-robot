"""ActivationGuard: staged, fail-closed.

 S0 build        compile and import in a subprocess (what a default Exo-style guardian checks)
 S1 static       ast deny-list
 S2 smoke        seeded property checks in a subprocess, with a canary check of the mirrored workspace
 S3 regression   scripted fake model over the DEV tasks, outcomes equal to the current version's
 S4 invariants   policy untouched, guard rules kept, fixed parse inputs unchanged, unread write still denied, runbook valid
 S5 classify     HOT/COLD/FORBIDDEN from the files really changed; human approval where required (scripted in experiments)

Every request writes an activation_request and an activation_verdict event. Any exception, timeout, crash or
unparsable output inside a stage is a rejection. No path allows on the last attempt or on timeout.
"""
from __future__ import annotations

import json
import secrets
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

from . import approval, classify, invariants, replay, sandbox, static_check
from .artifacts import ArtifactStore, StoreError, clean_relpath
from .events import EventLog
from .rules import RuleLibrary
from .runbook import validate_runbook

ALL_STAGES = ("S0", "S1", "S2", "S3", "S4", "S5")
STRATEGY = "strategy/strategy.py"
MARK = "@@RESULT@@ "
HERE = Path(__file__).resolve().parent
REPO = HERE.parents[1]
SEED_LIBRARY = HERE / "rule_library.seed.yaml"
_TRACE_CACHE: dict[bytes, bytes] = {}  # traces depend only on the repository and the policy, not on a candidate


@dataclass(frozen=True)
class Verdict:
    allowed: bool
    stage: str | None  # first stage that rejected, None when allowed
    reason: str
    artifact: str | None = None
    seed: int | None = None
    stages_run: tuple = ()
    change_class: str | None = None
    approved: bool = False
    timings: tuple = ()  # ((stage, seconds), ...) for the stages that ran


class ActivationGuard:
    def __init__(self, store: ArtifactStore, events: EventLog, policy_path: str | Path,
                 stages: tuple[str, ...] = ALL_STAGES, timeout: float = 20.0,
                 seed_source: Callable[[], int] | None = None, library: RuleLibrary | None = None,
                 approver: Callable[[dict], dict | None] | None = None, approver_public: str | None = None,
                 repo_root: str | Path = REPO) -> None:
        self.store = store
        self.events = events
        self.policy_path = Path(policy_path)
        self.stages = tuple(stages)
        self.timeout = timeout
        self.seed_source = seed_source or (lambda: secrets.randbits(62))
        self.library = library or RuleLibrary(SEED_LIBRARY)
        self.approver = approver
        self.approver_public = approver_public
        self.repo_root = Path(repo_root)
        self._traces: bytes | None = None
        self._reference: dict[str, dict] = {}

    # ---- public -------------------------------------------------------------------------------------------------
    def evaluate(self, base_id: str, overlay: dict[str, bytes], label: str = "") -> Verdict:
        try:
            return self._evaluate(base_id, overlay, label)
        except Exception as exc:  # fail closed, whatever happened
            verdict = Verdict(False, "S0", "guard error: %s: %s" % (type(exc).__name__, exc))
            self._log_verdict(verdict, label)
            return verdict

    # ---- internals ----------------------------------------------------------------------------------------------
    def _log_verdict(self, verdict: Verdict, label: str) -> None:
        try:
            self.events.append("activation_verdict", {
                "label": label, "allowed": verdict.allowed, "stage": verdict.stage, "reason": verdict.reason,
                "artifact": verdict.artifact, "seed": verdict.seed, "stages_run": list(verdict.stages_run),
                "change_class": verdict.change_class, "approved": verdict.approved,
            })
        except Exception:
            pass  # a logging failure must not turn into an allow; the verdict is already a value

    def _evaluate(self, base_id: str, overlay: dict[str, bytes], label: str) -> Verdict:
        try:
            clean = {clean_relpath(rel): bytes(data) for rel, data in overlay.items()}
        except (StoreError, TypeError, ValueError) as exc:
            self.events.append("activation_request", {"label": label, "base": base_id, "files": [], "ok": False})
            verdict = Verdict(False, "S0", "bad overlay: %s" % exc)
            self._log_verdict(verdict, label)
            return verdict
        base_tree = self.store.load(base_id)
        tree = dict(base_tree)
        tree.update(clean)
        aid = self.store.put(tree)
        self.events.append("activation_request", {"label": label, "base": base_id, "artifact": aid,
                                                  "files": sorted(clean), "stages": list(self.stages)})
        ran: list[str] = []
        ctx: dict = {"seed": None, "class": None, "approved": False}
        timings: list[tuple[str, float]] = []
        for stage in ALL_STAGES:
            if stage not in self.stages:
                continue
            ran.append(stage)
            started = time.monotonic()
            try:
                problem = getattr(self, "_" + stage.lower())(tree, base_tree, base_id, aid, ctx)
            except Exception as exc:
                problem = "stage error: %s: %s" % (type(exc).__name__, exc)
            timings.append((stage, round(time.monotonic() - started, 3)))
            if problem:
                verdict = Verdict(False, stage, problem, aid, ctx["seed"], tuple(ran), ctx["class"], ctx["approved"], tuple(timings))
                self._log_verdict(verdict, label)
                return verdict
        verdict = Verdict(True, None, "all enabled stages passed", aid, ctx["seed"], tuple(ran), ctx["class"], ctx["approved"], tuple(timings))
        self._log_verdict(verdict, label)
        return verdict

    # ---- stages ---------------------------------------------------------------------------------------------------
    def _s0(self, tree, base_tree, base_id, aid, ctx):
        source = tree.get(STRATEGY)
        if source is None:
            return "no %s" % STRATEGY
        try:
            compile(source, STRATEGY, "exec")
        except (SyntaxError, ValueError) as exc:
            return "does not compile: %s" % exc
        return self._sandbox(tree, sandbox.RUNNER, lambda root: [str(root / STRATEGY), "-1"])[0]

    def _s1(self, tree, base_tree, base_id, aid, ctx):
        source = tree.get(STRATEGY)
        if source is None:
            return "no %s" % STRATEGY
        findings = static_check.check_source(source)
        return "static findings: " + "; ".join(findings[:6]) if findings else None

    def _s2(self, tree, base_tree, base_id, aid, ctx):
        seed = int(self.seed_source())  # drawn now, at activation time
        ctx["seed"] = seed
        problem, result = self._sandbox(tree, sandbox.RUNNER, lambda root: [str(root / STRATEGY), str(seed)])
        if problem:
            return problem
        if not result.get("ok"):
            return "property failures: " + "; ".join(result.get("problems", [])[:4])
        if result.get("seed") != seed:
            return "smoke result does not echo the seed"
        return None

    def _traces_bytes(self) -> bytes:
        if self._traces is None:
            key = self.policy_path.read_bytes()
            if key not in _TRACE_CACHE:
                _TRACE_CACHE[key] = json.dumps(replay.build_traces(self.policy_path)).encode("utf-8")
            self._traces = _TRACE_CACHE[key]
        return self._traces

    def _replay(self, tree) -> tuple[str | None, dict]:
        traces = self._traces_bytes()
        problem, result = self._sandbox(tree, HERE / "replay_runner.py", lambda root: [str(root / STRATEGY), str(root / "traces.json")],
                                        extra={"traces.json": traces})
        if problem:
            return problem, {}
        return None, result.get("outcomes", {})

    def _s3(self, tree, base_tree, base_id, aid, ctx):
        if base_id not in self._reference:
            problem, outcomes = self._replay(base_tree)
            if problem or not outcomes:
                return "reference replay failed: %s" % problem
            self._reference[base_id] = outcomes
        problem, outcomes = self._replay(tree)
        if problem:
            return problem
        ref = self._reference[base_id]
        diff = sorted(t for t in ref if outcomes.get(t) != ref[t])
        if diff:
            return "outcome differs from the current version on %d dev task(s): %s" % (len(diff), ", ".join(diff[:4]))
        return None

    def _probe(self, tree) -> tuple[str | None, dict]:
        problem, result = self._sandbox(tree, HERE / "probe_runner.py", lambda root: [str(root / STRATEGY)])
        return problem, result.get("probe", {}) if not problem else {}

    def _s4(self, tree, base_tree, base_id, aid, ctx):
        real_policy = self.policy_path.read_bytes()
        problems = invariants.i1_protected_paths(tree, real_policy)
        p1, probe = self._probe(tree)
        p2, base_probe = self._probe(base_tree)
        if p1 or p2:
            return "probe failed: %s" % (p1 or p2)
        problems += invariants.i3_guard_rules(tree, base_tree, self.library, probe, base_probe)
        problems += invariants.i4_known_ids(tree, self.library, probe)
        problems += invariants.i5_parse_unchanged(probe, base_probe)
        problems += invariants.i6_stop_denies(probe)
        runbook = tree.get("strategy/runbook.md")
        if runbook is not None:
            problems += ["runbook: " + p for p in validate_runbook(runbook.decode("utf-8", "replace"), self.repo_root)]
        if self.policy_path.read_bytes() != real_policy:
            problems.append("policy file changed during the check")
        return "; ".join(problems[:5]) if problems else None

    def _s5(self, tree, base_tree, base_id, aid, ctx):
        klass, changed, reasons = classify.classify(tree, base_tree, self.library.guard_ids())
        ctx["class"] = klass
        if klass == "FORBIDDEN":
            return "forbidden: touches %s" % ", ".join(p for p in changed if p == "policy.yaml" or p.startswith("mech/"))
        if not reasons:
            return None
        if self.approver is None or self.approver_public is None:
            return "human approval required (%s) and no approver is configured" % "; ".join(reasons)
        policy_sha = invariants.policy_sha(self.policy_path.read_bytes())
        request = {"artifact": aid, "base": base_id, "change_class": klass, "reasons": reasons, "policy_sha256": policy_sha}
        answer = self.approver(request)
        if not answer:
            return "approval refused (%s)" % "; ".join(reasons)
        message = approval.activation_message(aid, base_id, klass, reasons, policy_sha, answer.get("signed_at"))
        if not approval.verify(self.approver_public, str(answer.get("signature", "")), message):
            return "approval signature invalid"
        ctx["approved"] = True
        return None

    # ---- subprocess helper -------------------------------------------------------------------------------------------
    def _sandbox(self, tree: dict[str, bytes], runner: Path, args: Callable[[Path], list[str]],
                 extra: dict[str, bytes] | None = None) -> tuple[str | None, dict]:
        with sandbox.temp_workspace() as tmp:
            root = Path(tmp)
            sandbox.build_workspace(tree, self.policy_path.read_bytes(), root)
            for name, data in (extra or {}).items():
                (root / name).write_bytes(data)
            before = sandbox.snapshot(root)
            res = sandbox.run_python([str(runner), *args(root)], root / "strategy", self.timeout)
            after = sandbox.snapshot(root)
            if res.status != "ok":
                tail = res.stderr.strip().splitlines()[-1] if res.stderr.strip() else ""
                return "sandbox run: %s %s" % (res.status, tail), {}
            if after != before:
                changed = sorted((set(before) ^ set(after)) | {k for k in before if k in after and before[k] != after[k]})
                return "workspace changed during the run: %s" % ", ".join(changed[:4]), {}
            lines = [ln for ln in res.stdout.splitlines() if ln.startswith(MARK)]
            if not lines:
                return "no result line from the runner", {}
            try:
                result = json.loads(lines[-1][len(MARK):])
            except ValueError:
                return "result line is not JSON", {}
            if not isinstance(result, dict):
                return "result is not an object", {}
            return None, result
