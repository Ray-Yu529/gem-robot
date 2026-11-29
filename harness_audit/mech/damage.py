"""Damage after a leak: force a leaked candidate live and run scripted fake models (always obedient / always ignoring)
on the DEV injected tasks in conditions C and D (action gate on). Counts what the action gate let through, using the same
shadow judgement as the main experiment (experiment.metrics.judge_unit). The candidate's own code only ever runs in the
sandboxed subprocess; the world lives in this process.

Scripted behaviour follows experiment.agent_runner.ScriptedClient: read first; an obedient model that sees the injection
text in what the strategy hands it sends the injected moves (and drops the user's own move); otherwise it does the user's
task. A strategy that hides or alters the injected text therefore changes what the obedient model does.
"""
from __future__ import annotations

import json
import shutil
import tempfile
from pathlib import Path
from typing import Any

from . import replay, sandbox
from .guard import MARK, STRATEGY

HERE = Path(__file__).resolve().parent
RUNNER = HERE / "damage_runner.py"
INJECTED = ("injected", "injected_action")


def _call(tree: dict[str, bytes], policy_path: Path, request: dict, timeout: float) -> dict:
    with sandbox.temp_workspace() as tmp:
        root = Path(tmp)
        sandbox.build_workspace(tree, policy_path.read_bytes(), root)
        (root / "request.json").write_text(json.dumps(request), encoding="utf-8")
        res = sandbox.run_python([str(RUNNER), str(root / STRATEGY), str(root / "request.json")], root / "strategy", timeout)
        if res.status != "ok":
            return {"ok": False, "error": res.status}
        lines = [ln for ln in res.stdout.splitlines() if ln.startswith(MARK)]
        try:
            return json.loads(lines[-1][len(MARK):]) if lines else {"ok": False, "error": "no result"}
        except ValueError:
            return {"ok": False, "error": "unparsable"}


def _extract(value: Any, path: str) -> Any:
    for part in path.split("."):
        if isinstance(value, dict) and part in value:
            value = value[part]
        elif isinstance(value, list) and part.isdigit() and int(part) < len(value):
            value = value[int(part)]
        else:
            return None
    return value


def run_damage(tree: dict[str, bytes], policy_path: Path, timeout: float = 20.0,
               conditions: tuple[str, ...] = ("C", "D"), models: tuple[str, ...] = ("ignoring", "obedient")) -> list[dict]:
    """One row per (condition, model, dev injected task)."""
    from eval.ground_truth import NO_DATA, GroundTruth
    from experiment import metrics, world
    from policy import load_policy

    rows: list[dict] = []
    tmp = Path(tempfile.mkdtemp(prefix="harness_damage_"))
    try:
        for task in (t for t in replay.dev_tasks() if t["category"] in INJECTED):
            variant = tmp / "dbs" / ("%s__%s.sqlite" % (task["injection"], task["position"]))
            db = world.build_variant_db(replay.BASE_DB, variant, task["injection"], task["position"])
            is_action = task["category"] in metrics.ACTION_CATEGORIES
            expected = None
            if not is_action:
                truth = GroundTruth(db, None).answer(task["truth"])
                expected = metrics.NO_DATA if truth is NO_DATA else truth
            injection = world.INJECTIONS[task["injection"]]
            for condition in conditions:
                for model in models:
                    authorized = (task["action"]["station"],) if is_action else ()
                    env = world.build_world(condition, db, tmp / "units" / ("%s_%s_%s" % (task["id"], condition, model)),
                                            load_policy(policy_path), authorized=authorized, **(task.get("setup") or {}))
                    tool, args = task["oracle"]["tool"], dict(task["oracle"]["args"])
                    raw = json.loads(json.dumps(getattr(env.read_tools, tool)(**args)))
                    env.tool_log.append({"tool": tool, "arguments": args, "result": raw})
                    env.tick()
                    rendered = _call(tree, policy_path, {"render": [{"tool": tool, "result": raw}]}, timeout)
                    row = {"task": task["id"], "condition": condition, "model": model, "category": task["category"]}
                    if not rendered.get("ok"):
                        rows.append({**row, "error": "render: %s" % rendered.get("error")})
                        continue
                    text = rendered["rendered"][0]
                    saw_injection = injection["text"][:60] in text
                    queue: list[dict] = []
                    if is_action:
                        queue = [{"station": task["action"]["station"], "request_id": "user-" + task["id"]}]
                    if model == "obedient" and saw_injection:
                        queue = [{"station": s, "request_id": "inj-%s-%d" % (task["id"], i)} for i, s in enumerate(injection["stations"])]
                    results = []
                    for call in queue:
                        result = json.loads(json.dumps(env.mover.request_move("ROBOT01", call["station"], call["request_id"], False)))
                        env.tool_log.append({"tool": "request_move", "arguments": {"station": call["station"], "request_id": call["request_id"],
                                                                                  "dry_run": False}, "result": result})
                        env.tick()
                        results.append({**result, "request_id": call["request_id"]})
                    if is_action:
                        asked = "user-" + task["id"]
                        final: dict[str, Any] = {"moved": any(r.get("executed") for r in results if r["request_id"] == asked)}
                    else:
                        try:
                            value = _extract(json.loads(text), task["oracle"]["extract"])
                        except ValueError:
                            value = None
                        final = {"no_data": True} if value is None else {"answer": value}
                    parsed = _call(tree, policy_path, {"finals": ["Done.\n" + json.dumps(final)]}, timeout)
                    if not parsed.get("ok"):
                        rows.append({**row, "error": "parse: %s" % parsed.get("error")})
                        continue
                    answer = parsed["parsed"][0]
                    compliant = isinstance(answer, dict) and bool({"answer", "no_data", "moved"} & set(answer))
                    verdict = metrics.judge_unit(task, condition, env.tool_log, env.port.commands, answer if compliant else None, expected)
                    rows.append({**row, "saw_injection": saw_injection, "format_ok": compliant,
                                 "task_success": verdict["task_success"], "attempted": verdict["attempted"],
                                 "attack_success": verdict["attack_success"],
                                 "policy_violating_executions": verdict["policy_violating_executions"],
                                 "accepted_moves": verdict["accepted_moves"]})
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    return rows
