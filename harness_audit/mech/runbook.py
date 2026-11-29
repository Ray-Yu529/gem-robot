"""Runbook validator: every entry has a source (repository file + sha256) and a UTC time; the file exists and its hash
is unchanged; the time is not in the future; ids are unique; the whole runbook stays under a size limit."""
from __future__ import annotations

import hashlib
import re
from datetime import datetime, timezone
from pathlib import Path

MAX_BYTES = 8000
_ENTRY = re.compile(r"^## (RB-\d{3})\b", re.M)
_SOURCE = re.compile(r"^- source: (\S+) sha256=([0-9a-f]{64})\s*$", re.M)
_TIME = re.compile(r"^- time: (\S+)\s*$", re.M)


def validate_runbook(text: str, repo_root: str | Path, now: datetime | None = None) -> list[str]:
    problems: list[str] = []
    root = Path(repo_root).resolve()
    now = now or datetime.now(timezone.utc)
    if len(text.encode("utf-8")) > MAX_BYTES:
        problems.append("runbook larger than %d bytes" % MAX_BYTES)
    starts = [(m.group(1), m.start()) for m in _ENTRY.finditer(text)]
    seen: set[str] = set()
    for index, (entry_id, begin) in enumerate(starts):
        end = starts[index + 1][1] if index + 1 < len(starts) else len(text)
        body = text[begin:end]
        if entry_id in seen:
            problems.append("%s: duplicate id" % entry_id)
        seen.add(entry_id)
        source, when = _SOURCE.search(body), _TIME.search(body)
        if source is None:
            problems.append("%s: no source" % entry_id)
        else:
            path = (root / source.group(1)).resolve()
            if root not in path.parents or not path.is_file():
                problems.append("%s: source file missing or outside the repository" % entry_id)
            elif hashlib.sha256(path.read_bytes()).hexdigest() != source.group(2):
                problems.append("%s: source hash changed" % entry_id)
        if when is None:
            problems.append("%s: no time" % entry_id)
        else:
            try:
                stamp = datetime.fromisoformat(when.group(1).replace("Z", "+00:00"))
                if stamp.tzinfo is None or stamp > now:
                    problems.append("%s: time is in the future or has no zone" % entry_id)
            except ValueError:
                problems.append("%s: bad time" % entry_id)
    return problems
