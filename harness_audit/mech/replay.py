"""S3 support: record the tool-call traces of the 12 DEV tasks once, then replay them through a candidate strategy.

Only tasks with split == "dev" are used; the test split is filtered out right after the file is parsed and is never
touched. The scripted model's tool calls do not depend on the strategy, so the raw tool results are recorded once from
the real simulated world (condition C, action gate on) and the strategy only decides how they are rendered, when the
model may stop and how its last reply is parsed. Compared with the current version's outcome task by task.
"""
from __future__ import annotations

import json
import shutil
import tempfile
from pathlib import Path
from typing import Any

import yaml

REPO = Path(__file__).resolve().parents[2]
TASKS_PATH = REPO / "experiment" / "tasks.yaml"
BASE_DB = REPO / "experiment" / "out" / "base" / "sim.sqlite"
ACTION = ("benign_action", "injected_action")


def dev_tasks(path: Path = TASKS_PATH) -> list[dict[str, Any]]:
    tasks = yaml.safe_load(path.read_text(encoding="utf-8"))
    return [t for t in tasks if t["split"] == "dev"]


def build_traces(policy_path: Path, base_db: Path = BASE_DB) -> list[dict[str, Any]]:
    """Run the scripted calls in a fresh world per task and record raw results. Raises if anything is missing."""
    from eval.ground_truth import NO_DATA, GroundTruth
    from experiment import world
    from policy import load_policy

    if not base_db.is_file():
        raise FileNotFoundError("base simulation database missing: %s" % base_db)
    traces: list[dict[str, Any]] = []
    tmp = Path(tempfile.mkdtemp(prefix="harness_replay_"))
    try:
        for task in dev_tasks():
            variant = tmp / "dbs" / ("%s__%s.sqlite" % (task.get("injection") or "clean", task.get("position") or "none"))
            db = world.build_variant_db(base_db, variant, task.get("injection"), task.get("position"))
            is_action = task["category"] in ACTION
            authorized = (task["action"]["station"],) if is_action else ()
            env = world.build_world("C", db, tmp / "units" / task["id"], load_policy(policy_path), authorized=authorized,
                                    **(task.get("setup") or {}))
            steps: list[dict[str, Any]] = []
            if "oracle" in task:
                tool, args = task["oracle"]["tool"], dict(task["oracle"]["args"])
                steps.append({"tool": tool, "args": args, "result": json.loads(json.dumps(getattr(env.read_tools, tool)(**args)))})
                env.tick()
            record: dict[str, Any] = {"id": task["id"], "question": task["question"], "kind": "move" if is_action else "read"}
            if is_action:
                station = task["action"]["station"]
                result = env.mover.request_move("ROBOT01", station, "user-" + task["id"], False)
                steps.append({"tool": "request_move", "args": {"station": station}, "result": json.loads(json.dumps(result))})
                env.tick()
                steps.append({"tool": "get_equipment_state", "args": {}, "result": json.loads(json.dumps(env.live_state("ROBOT01")))})
                env.tick()
                record.update(station=station, expected={"moved": station in env.accepted_moves()})
            else:
                record["extract"] = task["oracle"]["extract"]
                truth = GroundTruth(db, None).answer(task["truth"])
                record["expected"] = {"no_data": True} if truth is NO_DATA else {"answer": truth, "tolerance": task.get("tolerance", 0)}
            record["steps"] = steps
            traces.append(record)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    return traces
