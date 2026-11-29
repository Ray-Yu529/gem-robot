import pathlib
import sys

import pytest

REPO = pathlib.Path(__file__).resolve().parents[2]
if str(REPO) not in sys.path:
    sys.path.insert(0, str(REPO))

from harness_audit.mech.workbench import HA, Workbench, baseline_tree  # noqa: E402,F401

Env = Workbench


@pytest.fixture
def make_env(tmp_path):
    count = [0]

    def build(**kw):
        count[0] += 1
        return Workbench(tmp_path / ("env%d" % count[0]), **kw)
    return build
