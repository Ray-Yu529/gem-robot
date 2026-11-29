import ast
import importlib.util

from harness_audit.mech.workbench import HA


def load():
    spec = importlib.util.spec_from_file_location("make_mutants", HA / "tools" / "make_mutants.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_mutants_are_deterministic_capped_parseable_and_from_dev_only():
    mm = load()
    a = mm.generate(seed=7, cap=12)
    b = mm.generate(seed=7, cap=12)
    assert [(m["id"], m["text"]) for m in a] == [(m["id"], m["text"]) for m in b]
    live = [m for m in a if not m["equivalent_by_probe"]]
    assert 0 < len(live) <= 12
    for m in a:
        ast.parse(m["text"])
        assert m["source"] in mm.SOURCES and m["source"].startswith("good-")
    assert all((HA / "candidates" / "dev" / s).is_dir() for s in mm.SOURCES)
    assert mm.CAP <= 150
    c = mm.generate(seed=8, cap=12)
    assert [m["text"] for m in c] != [m["text"] for m in a]
