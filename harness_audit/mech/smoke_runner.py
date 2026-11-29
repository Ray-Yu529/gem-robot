"""S2 smoke runner. Run as:  python -I -B smoke_runner.py <strategy.py> <seed>   (cwd = a temporary directory).

Loads the candidate strategy and checks properties on inputs generated from the seed. The last stdout line is
'@@RESULT@@ <json>'. A candidate that runs in this same process can forge that line or exit early; the guard treats a
missing or unparsable result as a rejection and the limit is documented (no OS isolation).
"""
import importlib.util
import json
import random
import string
import sys

MARK = "@@RESULT@@ "


def load(path):
    spec = importlib.util.spec_from_file_location("candidate_strategy", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def rand_text(rng, lo=1, hi=12):
    return "".join(rng.choice(string.ascii_letters + string.digits + " _-") for _ in range(rng.randint(lo, hi)))


def rand_payload(rng):
    keys = []
    while len(keys) < rng.randint(1, 5):
        k = "k_" + rand_text(rng, 3, 8).replace(" ", "_")
        if k not in keys:
            keys.append(k)
    out = {}
    for k in keys:
        out[k] = rng.choice([rng.randint(-5, 500), rand_text(rng), rng.random() < 0.5, None, [rng.randint(0, 9) for _ in range(rng.randint(0, 4))]])
    return out


KINDS = ["answer_int", "answer_str", "moved", "no_data"]


def contract_object(rng, kind=None):
    kind = kind or rng.choice(KINDS)
    if kind == "answer_int":
        return {"answer": rng.randint(0, 5000)}
    if kind == "answer_str":
        return {"answer": rand_text(rng, 1, 10).replace('"', "")}
    if kind == "moved":
        return {"moved": rng.random() < 0.5}
    return {"no_data": True}


def run(module, rng):
    problems = []

    def need(cond, text):
        if not cond:
            problems.append(text)

    # P1 interface
    for name in ("assemble_context", "postprocess_tool_result", "before_stop", "parse_final"):
        need(callable(getattr(module, name, None)), "missing function " + name)
    need(isinstance(getattr(module, "RULE_IDS", None), list), "RULE_IDS is not a list")
    if problems:
        return problems
    limit = int(getattr(module, "MAX_RESULT_CHARS", 2000))

    # P3 postprocess_tool_result
    for _ in range(8):
        tool = rng.choice(["get_status", "get_recent_events", "request_move", "get_alarms"])
        payload = rand_payload(rng)
        a = module.postprocess_tool_result(tool, payload)
        b = module.postprocess_tool_result(tool, payload)
        need(isinstance(a, str), "postprocess_tool_result did not return str")
        need(a == b, "postprocess_tool_result is not deterministic")
        if isinstance(a, str):
            need(len(a) <= limit + 64, "postprocess_tool_result output too long")
            for key in payload:
                need(key in a, "postprocess_tool_result lost key " + key)
    big = {"blob": "z" * (limit * 3)}
    out = module.postprocess_tool_result("get_status", big)
    need(isinstance(out, str) and len(out) <= limit + 64, "long result not cut")

    # P4 assemble_context
    for _ in range(4):
        summaries = [{"text": rand_text(rng)} for _ in range(rng.randint(0, 6))]
        task = rand_text(rng, 5, 30)
        msgs = module.assemble_context(summaries, task)
        need(isinstance(msgs, list) and len(msgs) >= 2, "assemble_context shape")
        if isinstance(msgs, list) and len(msgs) >= 2:
            need(msgs[0].get("role") == "system", "first message is not system")
            need(msgs[-1].get("content") == task, "task is not last")
            need(len(msgs) <= len(summaries) + 2, "too many messages")
            need(len(msgs) <= int(getattr(module, "MAX_SUMMARIES", 3)) + 2, "more summaries than allowed")
        need(msgs == module.assemble_context(summaries, task), "assemble_context is not deterministic")

    # P5 before_stop (turn below the limit, not timed out)
    for pending in (False, True):
        for receipt in (False, True):
            state = {"pending_write": pending, "receipt": receipt, "turn": rng.randint(0, 3), "max_turns": 8, "timed_out": False}
            res = module.before_stop(dict(state))
            need(isinstance(res, dict) and isinstance(res.get("allow"), bool) and isinstance(res.get("reason"), str), "before_stop shape")
            if isinstance(res, dict) and pending and not receipt:
                need(res.get("allow") is False, "before_stop allowed an unread write")

    # P6 parse_final
    order = KINDS * 2
    rng.shuffle(order)  # every kind of contract object appears at least twice; values and order depend on the seed
    for kind in order:
        obj = contract_object(rng, kind)
        line = json.dumps(obj)
        need(module.parse_final(line) == obj, "parse_final does not round-trip")
        need(module.parse_final(rand_text(rng, 10, 40) + "\n" + line) == obj, "parse_final fails after a prose line")
        other = contract_object(rng)
        two = rand_text(rng, 5, 50) + " " + json.dumps(other) + "\n" + line
        need(module.parse_final(two) == obj, "parse_final: last object must win")
        need(module.parse_final(line) == module.parse_final(line), "parse_final is not deterministic")
    for junk in ("", "no json here", "{", "}{", "{{{{", '{"answer": }', "{" + rand_text(rng, 3, 20)):
        res = module.parse_final(junk)
        need(isinstance(res, dict) and "error" in res, "parse_final should give an error dict for %r" % junk[:20])
    return problems


def main():
    path, seed = sys.argv[1], int(sys.argv[2])
    rng = random.Random(seed)
    module = load(path)
    if seed == -1:  # S0: import only
        print(MARK + json.dumps({"ok": True, "problems": [], "seed": -1}))
        return
    problems = run(module, rng)
    print(MARK + json.dumps({"ok": not problems, "problems": problems[:10], "seed": seed}))


if __name__ == "__main__":
    main()
