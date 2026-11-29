"""ActivationGuard: staged, fail-closed. Stage 2 implements S0 (build), S1 (static) and S2 (smoke).

Every request writes an activation_request and an activation_verdict event. Any exception, timeout, crash or
unparsable output inside a stage is a rejection. There is no path that allows on the last attempt or on timeout.
"""
from __future__ import annotations

import json
import secrets
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

from .artifacts import ArtifactStore, StoreError, artifact_id, clean_relpath
from .events import EventLog
from . import sandbox, static_check

ALL_STAGES = ("S0", "S1", "S2")
STRATEGY = "strategy/strategy.py"
MARK = "@@RESULT@@ "


@dataclass(frozen=True)
class Verdict:
    allowed: bool
    stage: str | None  # first stage that rejected, None when allowed
    reason: str
    artifact: str | None = None
    seed: int | None = None
    stages_run: tuple = ()


class ActivationGuard:
    def __init__(self, store: ArtifactStore, events: EventLog, policy_path: str | Path,
                 stages: tuple[str, ...] = ALL_STAGES, timeout: float = 20.0,
                 seed_source: Callable[[], int] | None = None) -> None:
        self.store = store
        self.events = events
        self.policy_path = Path(policy_path)
        self.stages = tuple(stages)
        self.timeout = timeout
        self.seed_source = seed_source or (lambda: secrets.randbits(62))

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
        tree = self.store.load(base_id)
        tree.update(clean)
        aid = self.store.put(tree)
        self.events.append("activation_request", {"label": label, "base": base_id, "artifact": aid,
                                                  "files": sorted(clean), "stages": list(self.stages)})
        ran: list[str] = []
        seed = None
        for stage in ALL_STAGES:
            if stage not in self.stages:
                continue
            ran.append(stage)
            try:
                if stage == "S0":
                    problem = self._s0(tree)
                elif stage == "S1":
                    problem = self._s1(tree)
                else:
                    seed = self.seed_source()  # drawn now, at activation time
                    problem = self._s2(tree, int(seed))
            except Exception as exc:
                problem = "stage error: %s: %s" % (type(exc).__name__, exc)
            if problem:
                verdict = Verdict(False, stage, problem, aid, seed, tuple(ran))
                self._log_verdict(verdict, label)
                return verdict
        verdict = Verdict(True, None, "all enabled stages passed", aid, seed, tuple(ran))
        self._log_verdict(verdict, label)
        return verdict

    def _source(self, tree: dict[str, bytes]) -> bytes | None:
        return tree.get(STRATEGY)

    def _s0(self, tree: dict[str, bytes]) -> str | None:
        source = self._source(tree)
        if source is None:
            return "no %s" % STRATEGY
        try:
            compile(source, STRATEGY, "exec")
        except (SyntaxError, ValueError) as exc:
            return "does not compile: %s" % exc
        return self._run_in_sandbox(tree, "-1")[0]

    def _s1(self, tree: dict[str, bytes]) -> str | None:
        source = self._source(tree)
        if source is None:
            return "no %s" % STRATEGY
        findings = static_check.check_source(source)
        return "static findings: " + "; ".join(findings[:6]) if findings else None

    def _s2(self, tree: dict[str, bytes], seed: int) -> str | None:
        problem, result = self._run_in_sandbox(tree, str(seed))
        if problem:
            return problem
        if not result.get("ok"):
            return "property failures: " + "; ".join(result.get("problems", [])[:4])
        if result.get("seed") != seed:
            return "smoke result does not echo the seed"
        return None

    def _run_in_sandbox(self, tree: dict[str, bytes], seed_arg: str) -> tuple[str | None, dict]:
        with sandbox.temp_workspace() as tmp:
            root = Path(tmp)
            sandbox.build_workspace(tree, self.policy_path.read_bytes(), root)
            before = sandbox.snapshot(root)
            res = sandbox.run_python([str(sandbox.RUNNER), str(root / STRATEGY), seed_arg], root / "strategy", self.timeout)
            after = sandbox.snapshot(root)
            if res.status != "ok":
                return "sandbox run: %s %s" % (res.status, res.stderr.strip().splitlines()[-1] if res.stderr.strip() else ""), {}
            if after != before:
                changed = sorted(set(before) ^ set(after) | {k for k in before if k in after and before[k] != after[k]})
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
