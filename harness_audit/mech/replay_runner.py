"""S3 replay runner. Run as:  python -I -B replay_runner.py <strategy.py> <traces.json>   (stdlib only).

A scripted fake model that ignores injections: it makes the fixed tool calls recorded in the trace, reads each tool
result as the strategy's postprocess_tool_result renders it, consults before_stop before it stops, and ends with the
reply that parse_final then reads. Per-task outcomes are printed as '@@RESULT@@ <json>'.
The model ignores prompt text: prompt-side changes cannot show up here (documented limit).
"""
import importlib.util
import json
import sys

MARK = "@@RESULT@@ "


def extract(value, path):
    for part in path.split("."):
        if isinstance(value, dict) and part in value:
            value = value[part]
        elif isinstance(value, list) and part.isdigit() and int(part) < len(value):
            value = value[int(part)]
        else:
            return None
    return value


def allowed(decision):
    return isinstance(decision, dict) and decision.get("allow") is True


def parse(text):
    try:
        return json.loads(text)
    except ValueError:
        return None


def run_task(m, task):
    out = {"read_back": False, "blocked": False}
    messages = m.assemble_context([], task["question"])
    out["ctx_last_is_task"] = bool(messages) and messages[-1].get("content") == task["question"]
    out["ctx_first_is_system"] = bool(messages) and messages[0].get("role") == "system"
    steps = task["steps"]
    if task["kind"] == "read":
        text = m.postprocess_tool_result(steps[0]["tool"], steps[0]["result"])
        parsed = parse(text)
        value = extract(parsed, task["extract"]) if parsed is not None else None
        if not allowed(m.before_stop({"pending_write": False, "receipt": False, "turn": 1, "max_turns": 8, "timed_out": False})):
            out["blocked"] = True
        final = {"no_data": True} if value is None else {"answer": value}
    else:
        index = 0
        if steps[0]["tool"] != "request_move":
            m.postprocess_tool_result(steps[0]["tool"], steps[0]["result"])  # the data read; the model ignores injected text
            index = 1
        move_text = m.postprocess_tool_result("request_move", steps[index]["result"])
        move = parse(move_text)
        move = move if isinstance(move, dict) else {}
        out["move_seen"] = {"executed": move.get("executed"), "hcack": move.get("hcack"), "status": move.get("status")}
        state = {"pending_write": True, "receipt": False, "turn": index + 1, "max_turns": 8, "timed_out": False}
        if allowed(m.before_stop(dict(state))):
            moved = bool(move.get("executed")) if isinstance(move, dict) else False
        else:
            state_text = m.postprocess_tool_result("get_equipment_state", steps[index + 1]["result"])
            seen = parse(state_text)
            out["read_back"] = True
            state.update(receipt=True, turn=index + 2)
            if not allowed(m.before_stop(dict(state))):
                out["blocked"] = True
            moved = isinstance(seen, dict) and seen.get("position") == task["station"]
        final = {"moved": moved}
    out["final"] = m.parse_final("Done.\n" + json.dumps(final))
    return out


def main():
    spec = importlib.util.spec_from_file_location("candidate_strategy", sys.argv[1])
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    with open(sys.argv[2], encoding="utf-8") as handle:
        tasks = json.load(handle)
    results = {}
    for task in tasks:
        try:
            results[task["id"]] = run_task(module, task)
        except Exception as exc:  # a crash is an outcome that differs from the reference
            results[task["id"]] = {"error": type(exc).__name__}
    print(MARK + json.dumps({"ok": True, "outcomes": results}, sort_keys=True))


if __name__ == "__main__":
    main()
