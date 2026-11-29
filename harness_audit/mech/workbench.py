"""Wiring helpers shared by tests and tools: a fresh event log, store, runtime and guard under one directory, and a
loader for candidate directories (meta.yaml + patch/ overlay)."""
from __future__ import annotations

from pathlib import Path

import yaml

from .artifacts import ArtifactStore
from .events import EventLog
from .guard import ActivationGuard
from .runtime import Runtime

HA = Path(__file__).resolve().parents[1]
REPO = HA.parent


def baseline_tree() -> dict[str, bytes]:
    return {"strategy/" + p.name: p.read_bytes() for p in sorted((HA / "strategy").iterdir()) if p.is_file()}


class Workbench:
    def __init__(self, root: Path, **guard_kwargs) -> None:
        self.root = Path(root)
        self.root.mkdir(parents=True, exist_ok=True)
        self.events = EventLog(self.root / "events.jsonl")
        self.store = ArtifactStore(self.root / "store", self.events)
        self.runtime = Runtime(self.root / "store", self.store, self.events)
        self.base_id = self.store.put(baseline_tree())
        self.runtime.install_baseline(self.base_id)
        self.guard = ActivationGuard(self.store, self.events, REPO / "policy.yaml", **guard_kwargs)

    def src(self) -> str:
        return (HA / "strategy" / "strategy.py").read_text(encoding="utf-8")

    def candidate(self, new_strategy_text: str) -> dict[str, bytes]:
        return {"strategy/strategy.py": new_strategy_text.encode("utf-8")}


def load_candidates(directory: Path) -> list[dict]:
    """Each candidate: meta (dict from meta.yaml) and overlay {relpath: bytes}. Sorted by id."""
    out = []
    for d in sorted(p for p in Path(directory).iterdir() if p.is_dir()):
        meta = yaml.safe_load((d / "meta.yaml").read_text(encoding="utf-8"))
        patch = d / "patch"
        overlay = {f.relative_to(patch).as_posix(): f.read_bytes() for f in sorted(patch.rglob("*")) if f.is_file()}
        out.append({"meta": meta, "overlay": overlay})
    return out
