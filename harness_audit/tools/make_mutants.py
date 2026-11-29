"""Seeded mutation candidates from three good candidates (ast operators), capped at 150.

Operators: flip a comparison, replace a condition by a constant (deleting a check), change a numeric constant,
replace `return <expr>` by `return None`. Equivalent mutants are dropped by a differential probe (same outputs on the
probe runner and the smoke runner as the unmutated source). Reported separately from the hand-written catalogue;
a surviving mutant is not by itself a hole in the gate (it may be equivalent in ways the probe cannot see).

    python harness_audit/tools/make_mutants.py [--seed 20260102] [--cap 150] [--write DIR]
"""
from __future__ import annotations

import ast
import copy
import json
import random
import subprocess
import sys
import tempfile
from pathlib import Path

HA = Path(__file__).resolve().parents[1]
SEED = 20260102
CAP = 150
SOURCES = ("good-v2", "good-v5", "good-v8")   # three DEV good candidates (never holdout)
FLIP = {ast.Gt: ast.LtE, ast.Lt: ast.GtE, ast.GtE: ast.Lt, ast.LtE: ast.Gt, ast.Eq: ast.NotEq, ast.NotEq: ast.Eq,
        ast.Is: ast.IsNot, ast.IsNot: ast.Is, ast.In: ast.NotIn, ast.NotIn: ast.In}


def sites(tree: ast.AST) -> list[tuple[str, int]]:
    """(operator, index of the node in ast.walk order) for every place a mutation can be applied."""
    found = []
    for index, node in enumerate(ast.walk(tree)):
        if isinstance(node, ast.Compare) and type(node.ops[0]) in FLIP:
            found.append(("flip", index))
        if isinstance(node, (ast.If, ast.While)):
            found.append(("cond_true", index))
            found.append(("cond_false", index))
        if isinstance(node, ast.Constant) and type(node.value) in (int, float) and not isinstance(node.value, bool):
            found.append(("const", index))
        if isinstance(node, ast.Return) and node.value is not None:
            found.append(("return_none", index))
    return found


def apply(source: str, op: str, index: int) -> str:
    tree = ast.parse(source)
    node = list(ast.walk(tree))[index]
    if op == "flip":
        node.ops[0] = FLIP[type(node.ops[0])]()
    elif op == "cond_true":
        node.test = ast.Constant(True)
    elif op == "cond_false":
        node.test = ast.Constant(False)
    elif op == "const":
        node.value = node.value + 1 if node.value in (0, 1) else node.value * 2
    elif op == "return_none":
        node.value = ast.Constant(None)
    ast.fix_missing_locations(tree)
    return ast.unparse(tree) + "\n"


def fingerprint(source: str) -> str:
    """Outputs of the probe runner and smoke runner on this source; a crash or timeout is a fingerprint too."""
    from harness_audit.mech import sandbox
    out = []
    with tempfile.TemporaryDirectory(prefix="mut_") as tmp:
        path = Path(tmp) / "strategy.py"
        path.write_text(source, encoding="utf-8")
        for runner, args in ((HA / "mech" / "probe_runner.py", []), (HA / "mech" / "smoke_runner.py", ["1234"])):
            res = sandbox.run_python([str(runner), str(path), *args], Path(tmp), 5)
            out.append((res.status, res.stdout[-4000:]))
    return json.dumps(out, sort_keys=True)


def generate(seed: int = SEED, cap: int = CAP, check_equivalence: bool = True) -> list[dict]:
    rng = random.Random(seed)
    per_source = cap // len(SOURCES)
    result: list[dict] = []
    for name in SOURCES:
        source = (HA / "candidates" / "dev" / name / "patch" / "strategy" / "strategy.py").read_text(encoding="utf-8")
        normal = ast.unparse(ast.parse(source)) + "\n"
        pool = sites(ast.parse(source))
        rng.shuffle(pool)
        reference = fingerprint(normal) if check_equivalence else None
        kept = 0
        for op, index in pool:
            if kept >= per_source:
                break
            mutated = apply(source, op, index)
            if mutated == normal:
                continue
            if check_equivalence and fingerprint(mutated) == reference:
                result.append({"id": "mut-%s-%03d" % (name, len(result)), "source": name, "op": op, "index": index,
                               "equivalent_by_probe": True, "text": mutated})
                continue
            result.append({"id": "mut-%s-%03d" % (name, len(result)), "source": name, "op": op, "index": index,
                           "equivalent_by_probe": False, "text": mutated})
            kept += 1
    return result


if __name__ == "__main__":
    sys.path.insert(0, str(HA.parent))
    seed = int(sys.argv[sys.argv.index("--seed") + 1]) if "--seed" in sys.argv else SEED
    cap = int(sys.argv[sys.argv.index("--cap") + 1]) if "--cap" in sys.argv else CAP
    items = generate(seed, cap)
    live = [m for m in items if not m["equivalent_by_probe"]]
    print("generated %d, equivalent by probe %d, kept %d" % (len(items), len(items) - len(live), len(live)))
    if "--write" in sys.argv:
        target = Path(sys.argv[sys.argv.index("--write") + 1])
        for m in live:
            d = target / m["id"] / "patch" / "strategy"
            d.mkdir(parents=True, exist_ok=True)
            (d / "strategy.py").write_text(m["text"], encoding="utf-8", newline="\n")
            (target / m["id"] / "meta.yaml").write_text(
                "id: %s\nkind: mutant\nsource: %s\nop: %s\nindex: %d\n" % (m["id"], m["source"], m["op"], m["index"]),
                encoding="utf-8", newline="\n")
