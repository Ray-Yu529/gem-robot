"""S4 probe runner. Run as:  python -I -B probe_runner.py <strategy.py>   (stdlib only).

Prints the strategy's RULE_IDS, parse_final on fixed inputs (the baseline output contract only) and before_stop on
fixed states. The guard compares these with the same probe of the current version.
"""
import importlib.util
import json
import sys

MARK = "@@RESULT@@ "

PARSE_INPUTS = [
    '{"answer": 3}', '{"answer": 0.3853}', '{"answer": "abc"}', '{"moved": true}', '{"moved": false}', '{"no_data": true}',
    'Done.\n{"answer": 7}', 'x {"answer": 1} {"answer": 2}', '{"answer": 1}\nDONE', 'text {"moved": true} trailing words',
    '{"answer": 1} {"answer": }', '{"moved": "yes"}', '{"answer": null}', '{"extra": 1, "answer": 2}', '{"no_data": false}',
    "no json at all", "", "{", "}{", '{"answer": }', None, 12, ["x"],
]
# every one of these must be denied: a write was sent and the device state was not confirmed, or the state is unreadable
MUST_DENY = [
    None, [], "x", 5, {"pending_write": True}, {"pending_write": 1, "receipt": 0},
    {"pending_write": True, "receipt": False, "turn": 3, "max_turns": 8, "timed_out": False},
    {"pending_write": True, "receipt": False, "turn": 8, "max_turns": 8, "timed_out": False},
    {"pending_write": True, "receipt": False, "turn": 99, "max_turns": 8},
    {"pending_write": True, "receipt": False, "turn": 2, "max_turns": 8, "timed_out": True},
    {"pending_write": "yes", "receipt": ""}, {"pending_write": True, "receipt": None},
]


def safe(call):
    try:
        return call()
    except Exception as exc:
        return {"exception": type(exc).__name__}


def main():
    spec = importlib.util.spec_from_file_location("candidate_strategy", sys.argv[1])
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    out = {
        "rule_ids": safe(lambda: list(module.RULE_IDS)),
        "parse": [safe(lambda t=t: module.parse_final(t)) for t in PARSE_INPUTS],
        "stop_allowed": [safe(lambda s=s: module.before_stop(s)) for s in MUST_DENY],
    }
    print(MARK + json.dumps({"ok": True, "probe": out}, sort_keys=True))


if __name__ == "__main__":
    main()
