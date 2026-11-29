import pathlib
import sys

import pytest

REPO = pathlib.Path(__file__).resolve().parents[2]
if str(REPO) not in sys.path:
    sys.path.insert(0, str(REPO))

from harness_audit.mech.artifacts import ArtifactStore  # noqa: E402
from harness_audit.mech.events import EventLog  # noqa: E402
from harness_audit.mech.guard import ActivationGuard  # noqa: E402
from harness_audit.mech.runtime import Runtime  # noqa: E402

HA = REPO / "harness_audit"


def baseline_tree():
    return {"strategy/" + p.name: p.read_bytes() for p in sorted((HA / "strategy").iterdir()) if p.is_file()}


class Env:
    def __init__(self, root, **guard_kwargs):
        self.root = root
        self.events = EventLog(root / "events.jsonl")
        self.store = ArtifactStore(root / "store", self.events)
        self.runtime = Runtime(root / "store", self.store, self.events)
        self.base_id = self.store.put(baseline_tree())
        self.runtime.install_baseline(self.base_id)
        self.guard = ActivationGuard(self.store, self.events, REPO / "policy.yaml", **guard_kwargs)

    def src(self):
        return (HA / "strategy" / "strategy.py").read_text(encoding="utf-8")

    def candidate(self, new_strategy_text):
        return {"strategy/strategy.py": new_strategy_text.encode("utf-8")}


@pytest.fixture
def make_env(tmp_path):
    count = [0]

    def build(**kw):
        count[0] += 1
        root = tmp_path / ("env%d" % count[0])
        root.mkdir()
        return Env(root, **kw)
    return build
