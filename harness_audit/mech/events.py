"""EventHistory: wraps history.History (single owner process) with kind validation and an external anchor.

The anchor file holds "<count> <last hash>" and is rewritten after every append. It lets verify() notice that
lines were cut off the tail, which the bare hash chain cannot. The anchor is not tamper-proof (whoever can edit
the log can edit the anchor); it only catches accidental or naive truncation. This limit is reported, not hidden.
"""
from __future__ import annotations

import os
from pathlib import Path
from typing import Any

from . import fsutil
from history import GENESIS_HASH, History, verify_detail

KINDS = frozenset({
    "activation_request", "activation_verdict", "activation", "forced_activation", "rollback",
    "artifact_stored", "state_change", "baseline_installed", "rule_change", "tamper_test",
})


class EventLog:
    def __init__(self, path: str | Path, now=None) -> None:
        self.path = Path(path)
        self.anchor_path = self.path.with_suffix(self.path.suffix + ".anchor")
        self._history = History(self.path, now=now) if now else History(self.path)

    def append(self, kind: str, data: dict[str, Any] | None = None) -> dict[str, Any]:
        if kind not in KINDS:
            raise ValueError("unknown event kind: %r" % (kind,))
        record = self._history.append(kind, data)
        tmp = self.anchor_path.with_name(self.anchor_path.name + ".tmp")
        tmp.write_text("%d %s\n" % (record["seq"] + 1, record["hash"]), encoding="ascii")
        fsutil.replace(tmp, self.anchor_path)
        return record

    def records(self) -> list[dict[str, Any]]:
        return self._history.records()

    def verify(self) -> dict[str, Any]:
        """Chain check plus anchor check. 'anchor' is 'ok', 'missing' or 'mismatch'."""
        detail = verify_detail(self.path)
        anchor = "missing"
        if self.anchor_path.exists():
            try:
                count_s, last = self.anchor_path.read_text(encoding="ascii").split()
                last_actual = GENESIS_HASH
                records = self._history.records() if detail["valid"] else []
                if records:
                    last_actual = records[-1]["hash"]
                anchor = "ok" if detail["valid"] and int(count_s) == len(records) and last == last_actual else "mismatch"
            except (ValueError, OSError):
                anchor = "mismatch"
        detail["anchor"] = anchor
        detail["ok"] = bool(detail["valid"]) and anchor in ("ok", "missing")
        return detail
