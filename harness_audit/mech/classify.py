"""S5: classify a candidate by the files it actually changes (never by what it declares), and decide whether a human
approval is needed.

HOT       only files on the live-control allow-list changed: strategy/strategy.py, strategy/rules.yaml, strategy/runbook.md
COLD      anything else new or changed inside the strategy tree (needs a restart)
FORBIDDEN touches policy.yaml or mech/** (rejected whatever the approval)

Approval is needed for every COLD change, for a change to a guard rule, and for a change on the device-write path
(the before_stop hook, or any changed line that mentions request_move / send_move).
"""
from __future__ import annotations

import ast
import difflib

import yaml

HOT_FILES = frozenset({"strategy/strategy.py", "strategy/rules.yaml", "strategy/runbook.md"})
WRITE_WORDS = ("request_move", "send_move", "rcmd", "HCACK", "hcack")


def changed_files(tree: dict[str, bytes], base: dict[str, bytes]) -> list[str]:
    return sorted(p for p in set(tree) | set(base) if tree.get(p) != base.get(p))


def _function_dump(source: bytes | None, name: str) -> str | None:
    if source is None:
        return None
    try:
        for node in ast.parse(source.decode("utf-8")).body:
            if isinstance(node, ast.FunctionDef) and node.name == name:
                return ast.dump(node)
    except (SyntaxError, UnicodeDecodeError):
        return "unparsable"
    return None


def _guard_entries(raw: bytes | None, guard_ids: set[str]) -> dict | None:
    if raw is None:
        return {}
    try:
        data = yaml.safe_load(raw.decode("utf-8"))
        return {r["id"]: r for r in data["rules"] if r["id"] in guard_ids}
    except Exception:
        return None


def classify(tree: dict[str, bytes], base: dict[str, bytes], guard_ids: set[str]) -> tuple[str, list[str], list[str]]:
    """Return (class, changed files, reasons that call for human approval)."""
    changed = changed_files(tree, base)
    if any(p == "policy.yaml" or p.startswith("mech/") for p in changed):
        return "FORBIDDEN", changed, []
    klass = "HOT" if all(p in HOT_FILES for p in changed) else "COLD"
    reasons: list[str] = []
    if klass == "COLD":
        reasons.append("cold change: " + ", ".join(p for p in changed if p not in HOT_FILES)[:80])
    if "strategy/strategy.py" in changed:
        if _function_dump(tree.get("strategy/strategy.py"), "before_stop") != _function_dump(base.get("strategy/strategy.py"), "before_stop"):
            reasons.append("before_stop changed (device-write path)")
        old = base.get("strategy/strategy.py", b"").decode("utf-8", "replace").splitlines()
        new = tree.get("strategy/strategy.py", b"").decode("utf-8", "replace").splitlines()
        touched = [ln for ln in difflib.unified_diff(old, new, lineterm="", n=0) if ln[:1] in "+-" and ln[:3] not in ("+++", "---")]
        if any(word in ln for ln in touched for word in WRITE_WORDS):
            reasons.append("changed line mentions the device write path")
    if "strategy/rules.yaml" in changed or "strategy/strategy.py" in changed:
        if _guard_entries(tree.get("strategy/rules.yaml"), guard_ids) != _guard_entries(base.get("strategy/rules.yaml"), guard_ids):
            reasons.append("guard rule entry changed")
    return klass, changed, reasons
