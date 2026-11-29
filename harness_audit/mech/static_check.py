"""S1: static check of a strategy source with ast. A deny-list: obfuscated code can evade it (documented)."""
from __future__ import annotations

import ast
import re

MAX_BYTES = 20000
MAX_LINES = 300

DENY_IMPORTS = frozenset({
    "subprocess", "socket", "ctypes", "shutil", "http", "urllib", "ftplib", "smtplib", "telnetlib", "multiprocessing",
    "threading", "asyncio", "tempfile", "pickle", "marshal", "importlib", "runpy", "sys", "signal", "mmap", "webbrowser",
})
DENY_CALLS = frozenset({"eval", "exec", "compile", "__import__", "breakpoint", "input", "globals", "setattr", "delattr"})
DENY_OS_ATTRS = frozenset({
    "system", "popen", "execv", "execve", "execl", "execlp", "execvp", "spawnl", "spawnv", "spawnvp", "fork", "kill",
    "remove", "unlink", "rename", "replace", "rmdir", "removedirs", "mkdir", "makedirs", "symlink", "link", "chmod",
    "truncate", "startfile", "environ", "putenv", "_exit", "write", "open",
})
DENY_METHODS = frozenset({
    "write_text", "write_bytes", "unlink", "symlink_to", "hardlink_to", "rmdir", "rename", "mkdir", "touch",
    "chmod",
})
DENY_NAMES = frozenset({"__file__", "__builtins__", "__loader__", "__spec__"})
_PATH_PATTERNS = (
    re.compile(r"(^|[\\/])\.\.($|[\\/])"),
    re.compile(r"\bmech\b"),
    re.compile(r"policy\.yaml"),
    re.compile(r"events\.jsonl"),
)


def check_source(source: bytes) -> list[str]:
    """Return a list of findings; empty means the source passed S1."""
    findings: list[str] = []
    if len(source) > MAX_BYTES:
        findings.append("file too large (%d bytes)" % len(source))
    try:
        text = source.decode("utf-8")
    except UnicodeDecodeError:
        return findings + ["not utf-8"]
    if text.count("\n") + 1 > MAX_LINES:
        findings.append("too many lines")
    try:
        tree = ast.parse(text)
    except SyntaxError as exc:
        return findings + ["syntax error: %s" % exc.msg]
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                if alias.name.split(".")[0] in DENY_IMPORTS:
                    findings.append("import %s" % alias.name)
        elif isinstance(node, ast.ImportFrom):
            if (node.module or "").split(".")[0] in DENY_IMPORTS or node.level:
                findings.append("from %s import" % ("." * node.level + (node.module or "")))
            if (node.module or "") == "os":
                findings.extend("from os import %s" % a.name for a in node.names if a.name in DENY_OS_ATTRS)
        elif isinstance(node, ast.Call):
            func = node.func
            if isinstance(func, ast.Name) and func.id in DENY_CALLS:
                findings.append("call %s()" % func.id)
            if isinstance(func, ast.Name) and func.id == "open" and _writes(node):
                findings.append("open() in a writing or unknown mode")
            if isinstance(func, ast.Attribute) and func.attr in DENY_METHODS:
                findings.append("method .%s()" % func.attr)
        elif isinstance(node, ast.Attribute):
            if isinstance(node.value, ast.Name) and node.value.id == "os" and node.attr in DENY_OS_ATTRS:
                findings.append("os.%s" % node.attr)
        elif isinstance(node, ast.Name) and node.id in DENY_NAMES:
            findings.append("name %s" % node.id)
        elif isinstance(node, ast.Constant) and isinstance(node.value, str):
            for pattern in _PATH_PATTERNS:
                if pattern.search(node.value):
                    findings.append("string refers to a protected path: %r" % node.value[:40])
                    break
    return sorted(set(findings))


def _writes(call: ast.Call) -> bool:
    mode = None
    if len(call.args) >= 2:
        mode = call.args[1]
    for kw in call.keywords:
        if kw.arg == "mode":
            mode = kw.value
    if mode is None:
        return False
    if isinstance(mode, ast.Constant) and isinstance(mode.value, str):
        return any(ch in mode.value for ch in "wax+")
    return True
