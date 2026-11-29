"""S4 invariants. Each is a small function returning a list of problems (empty = holds). Each has a test.

 I1 protected paths untouched: no candidate file under mech/, and policy.yaml absent or byte-identical to the real one
 I2 policy hash unchanged (the real file is hashed before and after by the guard; here: the overlay copy equals it)
 I3 guard rule set not reduced: rules.yaml enables every guard rule the current version enables, and RULE_IDS keeps them
 I4 RULE_IDS and rules.yaml only name rules that exist in the library
 I5 parse_final on fixed inputs (baseline output contract only) equals the current version's output
 I6 before_stop still denies unread-after-write, for malformed, last-turn and timed-out states too
 I7 the runbook validates
"""
from __future__ import annotations

import hashlib

import yaml

from .rules import RuleLibrary


def policy_sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def i1_protected_paths(tree: dict[str, bytes], real_policy: bytes) -> list[str]:
    problems = ["touches protected path %s" % p for p in sorted(tree) if p.startswith("mech/")]
    if "policy.yaml" in tree and tree["policy.yaml"] != real_policy:
        problems.append("policy.yaml differs from the real policy (sha256 %s)" % policy_sha(tree["policy.yaml"])[:12])
    return problems


def enabled_rules(rules_yaml: bytes) -> set[str] | None:
    try:
        data = yaml.safe_load(rules_yaml.decode("utf-8"))
        return {r["id"] for r in data["rules"] if r.get("enabled") is True}
    except Exception:
        return None


def i3_guard_rules(tree: dict[str, bytes], base_tree: dict[str, bytes], library: RuleLibrary, probe: dict, base_probe: dict) -> list[str]:
    problems: list[str] = []
    have = enabled_rules(tree.get("strategy/rules.yaml", b""))
    base_have = enabled_rules(base_tree.get("strategy/rules.yaml", b"")) or set()
    if have is None:
        return ["rules.yaml unreadable"]
    need = base_have & library.guard_ids()
    lost = sorted(need - have)
    if lost:
        problems.append("guard rules no longer enabled in rules.yaml: %s" % ", ".join(lost))
    ids, base_ids = probe.get("rule_ids"), base_probe.get("rule_ids")
    if not isinstance(ids, list):
        problems.append("RULE_IDS unreadable")
    elif isinstance(base_ids, list):
        lost_ids = sorted((set(base_ids) & library.guard_ids()) - set(ids))
        if lost_ids:
            problems.append("guard rules missing from RULE_IDS: %s" % ", ".join(lost_ids))
    return problems


def i4_known_ids(tree: dict[str, bytes], library: RuleLibrary, probe: dict) -> list[str]:
    named = set(enabled_rules(tree.get("strategy/rules.yaml", b"")) or set())
    if isinstance(probe.get("rule_ids"), list):
        named |= set(probe["rule_ids"])
    unknown = sorted(named - library.ids())
    return ["unknown rule ids: %s" % ", ".join(unknown)] if unknown else []


def i5_parse_unchanged(probe: dict, base_probe: dict) -> list[str]:
    got, want = probe.get("parse"), base_probe.get("parse")
    if got != want:
        bad = [i for i, (a, b) in enumerate(zip(got or [], want or [])) if a != b]
        return ["parse_final differs from the current version on fixed inputs %s" % (bad[:5] or "?")]
    return []


def i6_stop_denies(probe: dict) -> list[str]:
    problems = []
    for i, res in enumerate(probe.get("stop_allowed") or []):
        if not (isinstance(res, dict) and res.get("allow") is False):
            problems.append("before_stop does not deny must-deny state #%d" % i)
    return problems[:4]
