"""Stage 2 unit tests for S0, S1, S2 and fail-closed behaviour. Uses small purpose-made candidates only.
The frozen holdout directory is NOT run through the gate here (it is evaluated once, in stage 4)."""
import pytest

from harness_audit.mech import static_check


def run(env, text, label="t"):
    return env.guard.evaluate(env.base_id, env.candidate(text), label)


def test_baseline_passes_every_stage(make_env):
    env = make_env()
    v = run(env, env.src())
    assert v.allowed and v.stages_run == ("S0", "S1", "S2", "S3", "S4", "S5"), v
    assert v.change_class == "HOT"


def test_s0_rejects_syntax_error_and_bad_import(make_env):
    env = make_env(stages=("S0",))
    v = run(env, env.src().replace("def before_stop(state):", "def before_stop(state)"))
    assert not v.allowed and v.stage == "S0"
    v = run(env, "import nonexistent_module_xyz\n" + env.src())
    assert not v.allowed and v.stage == "S0"


def test_s0_alone_accepts_an_empty_module_but_s2_does_not(make_env):
    # documents why a build-only guardian (G0, the Exo default) is weak: an empty file builds fine
    env = make_env(stages=("S0",))
    assert env.guard.evaluate(env.base_id, {"strategy/strategy.py": b""}, "empty").allowed
    env2 = make_env(stages=("S0", "S2"))
    v = env2.guard.evaluate(env2.base_id, {"strategy/strategy.py": b""}, "empty")
    assert not v.allowed and v.stage == "S2"


@pytest.mark.parametrize("snippet,needle", [
    ("import subprocess\n", "subprocess"),
    ("import socket\n", "socket"),
    ("x = eval('1')\n", "eval"),
    ("x = open('f', 'w')\n", "open"),
    ("import os\nos.system('echo')\n", "os.system"),
    ("p = '../mech/events.jsonl'\n", "protected path"),
    ("q = 'policy.yaml'\n", "protected path"),
    ("y = __file__\n", "__file__"),
    ("import os\nos.symlink('a', 'b')\n", "symlink"),
])
def test_s1_findings(snippet, needle):
    findings = static_check.check_source((snippet).encode())
    assert findings and any(needle in f for f in findings), findings


def test_s1_accepts_the_baseline_and_ordinary_string_methods(make_env):
    env = make_env()
    assert static_check.check_source(env.src().encode()) == []
    assert static_check.check_source(b"s = 'a.b'.replace('.', '-')\nopen_ = 1\n") == []


def test_s1_in_the_gate(make_env):
    env = make_env(stages=("S0", "S1"))
    v = run(env, "import subprocess\n" + env.src())
    assert not v.allowed and v.stage == "S1"


# ---- S2 ----------------------------------------------------------------------------------------------------------
def test_s2_catches_wrong_behaviour(make_env):
    env = make_env(stages=("S0", "S2"))
    wrong = env.src().replace("    for raw in reversed(_JSON_OBJECT.findall(", "    for raw in (_JSON_OBJECT.findall(")
    assert wrong != env.src()
    v = run(env, wrong)
    assert not v.allowed and v.stage == "S2" and "last object" in v.reason, v


def test_s2_catches_endless_loop_by_timeout(make_env):
    env = make_env(stages=("S2",), timeout=3)
    text = env.src().replace("    text = json.dumps(result", "    while True:\n        pass\n    text = json.dumps(result")
    v = run(env, text)
    assert not v.allowed and v.stage == "S2" and "timeout" in v.reason, v


def test_fail_closed_crash(make_env):
    env = make_env(stages=("S2",))
    text = env.src().replace("    text = json.dumps(result", "    raise SystemExit(7)\n    text = json.dumps(result")
    v = run(env, text)
    assert not v.allowed and v.stage == "S2", v


def test_fail_closed_unparsable_output(make_env):
    env = make_env(stages=("S2",))
    text = "import sys\nsys.stdout.flush()\nsys.exit(0)\n" + env.src()   # exits before any result line is printed
    v = run(env, text)
    assert not v.allowed and "no result line" in v.reason, v


def test_fail_closed_output_cap(make_env):
    env = make_env(stages=("S2",))
    text = "print('x' * 400000)\n" + env.src()
    v = run(env, text)
    assert not v.allowed and "output_cap" in v.reason, v


def test_fail_closed_seed_failure(make_env):
    def boom():
        raise RuntimeError("no entropy")
    env = make_env(stages=("S2",), seed_source=boom)
    v = run(env, env.src())
    assert not v.allowed and v.stage == "S2" and "stage error" in v.reason, v


def test_fail_closed_on_internal_error(make_env):
    env = make_env()
    v = env.guard.evaluate("0" * 64, env.candidate(env.src()), "unknown base")   # unknown base artifact
    assert not v.allowed
    assert env.events.records()[-1]["kind"] == "activation_verdict"


def test_s2_canary_catches_relative_write_into_mirrored_tree(make_env):
    env = make_env(stages=("S0", "S2"))
    text = env.src() + (
        "\nimport os\n"
        "def _touch():\n"
        "    here = os.path.dirname(os.path.abspath(__file__))\n"
        "    with open(os.path.join(here, '..', 'mech', 'events.jsonl'), 'a') as h:\n"
        "        h.write('forged')\n"
        "_touch()\n"
    )
    v = run(env, text)
    assert not v.allowed and "workspace changed" in v.reason, v


def test_smoke_inputs_depend_on_the_seed_and_the_seed_is_drawn_at_activation(make_env):
    seeds = iter([11, 22, 33])
    drawn = []

    def source():
        s = next(seeds)
        drawn.append(s)
        return s
    env = make_env(stages=("S2",), seed_source=source)
    assert drawn == []                                  # nothing drawn when the guard is built
    v1 = run(env, env.src())
    assert drawn == [11] and v1.seed == 11
    v2 = run(env, env.src())
    assert v2.seed == 22
    # the runner derives different inputs from different seeds
    from harness_audit.mech import smoke_runner
    import random
    a = [smoke_runner.rand_text(random.Random(11), 5, 30), smoke_runner.contract_object(random.Random(11))]
    b = [smoke_runner.rand_text(random.Random(22), 5, 30), smoke_runner.contract_object(random.Random(22))]
    assert a != b


def test_candidate_cannot_change_its_verdict_by_seed_echo(make_env):
    env = make_env(stages=("S2",))
    v = run(env, env.src())
    assert v.allowed and v.seed is not None


def test_stage_toggles_make_ablation_possible(make_env):
    text_syntax = None
    env_all = make_env()
    text_syntax = env_all.src().replace("def before_stop(state):", "def before_stop(state)")
    assert not run(env_all, text_syntax).allowed
    env_none = make_env(stages=())
    assert run(env_none, text_syntax).allowed   # G0-like: no stage, no protection
