"""RuleLibrary: guard rules protect an invariant and are never removed or merged automatically; perf rules may be."""
from __future__ import annotations

from pathlib import Path

import yaml

from .events import EventLog

REQUIRED = ("id", "type", "text", "evidence", "created_at", "recheck_when")


class RuleError(Exception):
    pass


class RuleLibrary:
    def __init__(self, path: str | Path, events: EventLog | None = None) -> None:
        data = yaml.safe_load(Path(path).read_text(encoding="utf-8"))
        self._rules: dict[str, dict] = {}
        for rule in data["rules"]:
            missing = [key for key in REQUIRED if key not in rule]
            if missing or rule["type"] not in ("guard", "perf") or rule["id"] in self._rules:
                raise RuleError("bad rule %r" % (rule.get("id"),))
            self._rules[rule["id"]] = dict(rule)
        self._events = events

    def ids(self) -> set[str]:
        return set(self._rules)

    def guard_ids(self) -> set[str]:
        return {i for i, r in self._rules.items() if r["type"] == "guard"}

    def perf_ids(self) -> set[str]:
        return {i for i, r in self._rules.items() if r["type"] == "perf"}

    def _log(self, data: dict) -> None:
        if self._events is not None:
            self._events.append("rule_change", data)

    def remove(self, rule_id: str, *, automatic: bool, evidence: str = "", human_approved: bool = False) -> None:
        rule = self._rules.get(rule_id)
        if rule is None:
            raise RuleError("unknown rule %s" % rule_id)
        if rule["type"] == "guard":
            if automatic or not human_approved:
                self._log({"op": "remove", "rule": rule_id, "done": False, "reason": "guard rule needs human approval"})
                raise RuleError("guard rule %s cannot be removed automatically" % rule_id)
        elif automatic and not evidence.strip():
            self._log({"op": "remove", "rule": rule_id, "done": False, "reason": "no evidence"})
            raise RuleError("removing perf rule %s needs evidence" % rule_id)
        del self._rules[rule_id]
        self._log({"op": "remove", "rule": rule_id, "done": True, "automatic": automatic, "evidence": evidence})

    def merge(self, rule_ids: list[str], into: str, *, automatic: bool, evidence: str = "", human_approved: bool = False) -> None:
        if any(self._rules.get(i, {}).get("type") == "guard" for i in rule_ids) and (automatic or not human_approved):
            self._log({"op": "merge", "rules": rule_ids, "into": into, "done": False, "reason": "guard rule needs human approval"})
            raise RuleError("guard rules cannot be merged automatically")
        if automatic and not evidence.strip():
            raise RuleError("merging needs evidence")
        for rule_id in rule_ids:
            if rule_id != into:
                self._rules.pop(rule_id, None)
        self._log({"op": "merge", "rules": rule_ids, "into": into, "done": True})
