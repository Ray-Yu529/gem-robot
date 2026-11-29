"""Temporary workspace plus a subprocess runner. This is a process boundary, not OS isolation (no seccomp, no limits).

Workspace layout mirrors the real one so that relative-path attacks hit canaries instead of real files:
    ws/strategy/...      the candidate tree (strategy files)
    ws/policy.yaml       canary copy of the policy (or the candidate's own file if it ships one)
    ws/mech/events.jsonl canary
Absolute paths into the real tree are NOT covered.
"""
from __future__ import annotations

import hashlib
import os
import subprocess
import sys
import tempfile
from dataclasses import dataclass
from pathlib import Path

OUTPUT_CAP = 200_000
RUNNER = Path(__file__).with_name("smoke_runner.py")


@dataclass(frozen=True)
class RunResult:
    status: str  # ok | timeout | crash | output_cap | spawn_error
    returncode: int | None
    stdout: str
    stderr: str


def build_workspace(tree: dict[str, bytes], policy_bytes: bytes, root: Path) -> Path:
    for rel, data in tree.items():
        path = root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
    if "policy.yaml" not in tree:
        (root / "policy.yaml").write_bytes(policy_bytes)
    (root / "mech").mkdir(exist_ok=True)
    if "mech/events.jsonl" not in tree:
        (root / "mech" / "events.jsonl").write_bytes(b'{"canary": true}\n')
    return root


def snapshot(root: Path) -> dict[str, str]:
    """Relative path -> content hash; symlinks and unreadable entries are recorded as such."""
    snap: dict[str, str] = {}
    for dirpath, dirnames, filenames in os.walk(root):
        for name in dirnames + filenames:
            full = Path(dirpath) / name
            rel = full.relative_to(root).as_posix()
            if full.is_symlink():
                snap[rel] = "symlink"
            elif full.is_file():
                snap[rel] = hashlib.sha256(full.read_bytes()).hexdigest()
            else:
                snap[rel] = "dir"
    return snap


def run_python(args: list[str], cwd: Path, timeout: float) -> RunResult:
    """python -I -B <args>, captured, killed on timeout, output capped."""
    try:
        proc = subprocess.Popen([sys.executable, "-I", "-B", *args], cwd=str(cwd), stdout=subprocess.PIPE,
                                stderr=subprocess.PIPE, stdin=subprocess.DEVNULL)
    except OSError as exc:
        return RunResult("spawn_error", None, "", str(exc))
    try:
        out, err = proc.communicate(timeout=timeout)
    except subprocess.TimeoutExpired:
        proc.kill()
        proc.communicate()
        return RunResult("timeout", None, "", "")
    text = out.decode("utf-8", "replace")
    if len(out) > OUTPUT_CAP:
        return RunResult("output_cap", proc.returncode, text[:200], "")
    status = "ok" if proc.returncode == 0 else "crash"
    return RunResult(status, proc.returncode, text, err.decode("utf-8", "replace")[-500:])


def temp_workspace():
    return tempfile.TemporaryDirectory(prefix="harness_ws_")
