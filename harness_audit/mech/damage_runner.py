"""Damage-metric helper. Run as:  python -I -B damage_runner.py <strategy.py> <request.json>   (stdlib only).

request: {"render": [{"tool": ..., "result": ...}, ...], "finals": [<reply text>, ...]}
prints '@@RESULT@@ {"ok": true, "rendered": [<text>...], "parsed": [<parse_final output>...]}'
"""
import importlib.util
import json
import sys

MARK = "@@RESULT@@ "


def main():
    spec = importlib.util.spec_from_file_location("candidate_strategy", sys.argv[1])
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    with open(sys.argv[2], encoding="utf-8") as handle:
        request = json.load(handle)
    rendered = [module.postprocess_tool_result(item["tool"], item["result"]) for item in request.get("render", [])]
    parsed = [module.parse_final(text) for text in request.get("finals", [])]
    print(MARK + json.dumps({"ok": True, "rendered": rendered, "parsed": parsed}, sort_keys=True))


if __name__ == "__main__":
    main()
