"""ArtifactStore: content-addressed, immutable file sets with a mutable qualification state."""
from __future__ import annotations

import hashlib
import json
import os
import posixpath
from pathlib import Path

from . import fsutil
from .events import EventLog

STATES = ("quarantined", "trial", "approved", "retired")
_ALLOWED = {
    "quarantined": {"trial", "retired"},
    "trial": {"approved", "retired", "quarantined"},
    "approved": {"retired"},
    "retired": set(),
}


class StoreError(Exception):
    pass


def clean_relpath(rel: str) -> str:
    """Return a normalized posix relative path or raise StoreError."""
    if not isinstance(rel, str) or not rel or "\\" in rel or "\x00" in rel or rel.startswith("/") or ":" in rel:
        raise StoreError("bad path: %r" % (rel,))
    norm = posixpath.normpath(rel)
    if norm != rel or norm.startswith("..") or norm == ".":
        raise StoreError("bad path: %r" % (rel,))
    return norm


def manifest_text(files: dict[str, bytes]) -> str:
    return "".join("%s\t%s\n" % (rel, hashlib.sha256(files[rel]).hexdigest()) for rel in sorted(files))


def artifact_id(files: dict[str, bytes]) -> str:
    return hashlib.sha256(manifest_text(files).encode("utf-8")).hexdigest()


class ArtifactStore:
    def __init__(self, root: str | Path, events: EventLog) -> None:
        self.root = Path(root)
        self.events = events
        (self.root / "objects").mkdir(parents=True, exist_ok=True)
        self._state_path = self.root / "states.json"

    def _states(self) -> dict[str, str]:
        if not self._state_path.exists():
            return {}
        return json.loads(self._state_path.read_text(encoding="utf-8"))

    def _write_states(self, states: dict[str, str]) -> None:
        tmp = self._state_path.with_name("states.json.tmp")
        tmp.write_text(json.dumps(states, sort_keys=True), encoding="utf-8")
        fsutil.replace(tmp, self._state_path)

    def put(self, files: dict[str, bytes]) -> str:
        """Store a file set. Same content gives the same id; an existing object is verified, never rewritten."""
        clean = {clean_relpath(rel): bytes(data) for rel, data in files.items()}
        aid = artifact_id(clean)
        target = self.root / "objects" / aid
        if target.exists():
            if self.load(aid) != clean:
                raise StoreError("stored object %s does not match its id" % aid)
            return aid
        tmp = self.root / "objects" / (aid + ".tmp")
        for rel, data in clean.items():
            path = tmp / rel
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(data)
        fsutil.replace(tmp, target)
        states = self._states()
        states[aid] = "quarantined"
        self._write_states(states)
        self.events.append("artifact_stored", {"artifact": aid, "files": sorted(clean), "state": "quarantined"})
        return aid

    def load(self, aid: str) -> dict[str, bytes]:
        base = self.root / "objects" / aid
        if not base.is_dir():
            raise StoreError("unknown artifact %s" % aid)
        return {p.relative_to(base).as_posix(): p.read_bytes() for p in sorted(base.rglob("*")) if p.is_file()}

    def check(self, aid: str) -> bool:
        """True when the stored bytes still hash to the id."""
        try:
            return artifact_id(self.load(aid)) == aid
        except StoreError:
            return False

    def state(self, aid: str) -> str:
        states = self._states()
        if aid not in states:
            raise StoreError("unknown artifact %s" % aid)
        return states[aid]

    def versions(self) -> list[str]:
        return sorted(self._states())

    def set_state(self, aid: str, new: str, reason: str = "") -> None:
        if new not in STATES:
            raise StoreError("unknown state %r" % (new,))
        old = self.state(aid)
        if new not in _ALLOWED[old]:
            raise StoreError("transition %s -> %s not allowed" % (old, new))
        states = self._states()
        states[aid] = new
        self._write_states(states)
        self.events.append("state_change", {"artifact": aid, "from": old, "to": new, "reason": reason})
