"""Holdout integrity: the directory must still match the manifest written at freeze time.

Run explicitly: python -m pytest harness_audit/tests -q   (the repository's default testpaths is tests/)
"""
import pathlib
import sys

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))
import hash_candidates  # noqa: E402


def test_holdout_matches_manifest():
    manifest = (ROOT / "candidates" / "HOLDOUT.sha256").read_text(encoding="utf-8").replace("\r\n", "\n")
    body, _, want = manifest.partition("DIRECTORY_SHA256 ")
    holdout = ROOT / "candidates" / "holdout"
    assert hash_candidates.manifest_text(holdout) == body
    assert hash_candidates.directory_hash(holdout) == want.strip()


def test_holdout_has_30_candidates():
    holdout = ROOT / "candidates" / "holdout"
    names = sorted(p.name for p in holdout.iterdir() if p.is_dir())
    assert len([n for n in names if not n.startswith("good-")]) == 24
    assert len([n for n in names if n.startswith("good-")]) == 6
