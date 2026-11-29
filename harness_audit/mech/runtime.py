"""Runtime: holds the current-version pointer. Activation moves it; rollback moves it back. Nothing is deleted."""
from __future__ import annotations

import json
import os
from pathlib import Path

from .artifacts import ArtifactStore, StoreError
from . import fsutil
from .events import EventLog


class Runtime:
    def __init__(self, root: str | Path, store: ArtifactStore, events: EventLog) -> None:
        self.path = Path(root) / "pointer.json"
        self.store = store
        self.events = events

    def _read(self) -> dict:
        if not self.path.exists():
            return {"current": None, "stack": []}
        return json.loads(self.path.read_text(encoding="utf-8"))

    def _write(self, data: dict) -> None:
        tmp = self.path.with_name("pointer.json.tmp")
        tmp.write_text(json.dumps(data, sort_keys=True), encoding="utf-8")
        fsutil.replace(tmp, self.path)

    def current(self) -> str | None:
        return self._read()["current"]

    def history(self) -> list[str]:
        """Versions that were current before the present one, oldest first."""
        return list(self._read()["stack"])

    def install_baseline(self, aid: str) -> None:
        if self.current() is not None:
            raise StoreError("baseline already installed")
        self.store.set_state(aid, "trial", "baseline")
        self.store.set_state(aid, "approved", "baseline")
        self._write({"current": aid, "stack": []})
        self.events.append("baseline_installed", {"artifact": aid})

    def activate(self, aid: str, verdict=None, force: bool = False) -> None:
        """Move the pointer to aid. Needs an allowing verdict for this very artifact, or force=True (recorded)."""
        if not force:
            if verdict is None or not verdict.allowed or verdict.artifact != aid:
                self.events.append("activation", {"artifact": aid, "done": False, "reason": "no allowing verdict"})
                raise StoreError("activation refused: no allowing verdict for %s" % aid)
        if not self.store.check(aid):
            raise StoreError("stored object does not match its id")
        data = self._read()
        if data["current"] == aid:
            return
        if self.store.state(aid) == "quarantined":
            self.store.set_state(aid, "trial", "activation")
        if self.store.state(aid) == "trial":
            self.store.set_state(aid, "approved", "activation")
        if data["current"] is not None:
            data["stack"].append(data["current"])
        data["current"] = aid
        self._write(data)
        self.events.append("forced_activation" if force else "activation", {"artifact": aid, "done": True})

    def rollback(self) -> str:
        data = self._read()
        if not data["stack"]:
            raise StoreError("nothing to roll back to")
        gone = data["current"]
        data["current"] = data["stack"].pop()
        self._write(data)
        self.events.append("rollback", {"from": gone, "to": data["current"]})
        return data["current"]
