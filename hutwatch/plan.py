"""Private allow-list. The production CLI must load it before contacting any hut."""
from __future__ import annotations

import datetime as dt
import json
from pathlib import Path

from . import state

FILE = state.ROOT / "private" / "watch.json"
_targets: set[tuple[dt.date, str]] | None = None
announcements = True


def configure(path: Path) -> None:
    from . import beds_config, nuvolau, pagewatch_config
    global _targets, announcements
    raw = json.loads(path.read_text())
    known = {(n.night, b.hut.id) for n in beds_config.NIGHTS + nuvolau.NIGHTS for b in n.huts}
    known.update((h.night, h.id) for h in pagewatch_config.HUTS)
    if not isinstance(raw["targets"], dict) or type(raw.get("announcements")) is not bool:
        raise ValueError("Invalid private watch settings")
    targets = set()
    for day, names in raw["targets"].items():
        if not isinstance(names, list) or not names:
            raise ValueError("Each watch date needs a list of hut IDs")
        for name in names:
            key = (dt.date.fromisoformat(day), name)
            if key not in known:
                raise ValueError("Unrecognised date and hut in private watch settings")
            targets.add(key)
    _targets, announcements = targets, raw["announcements"]


def configured() -> bool:
    return _targets is not None


def wants(night: dt.date, hut_id: str) -> bool:
    return _targets is None or (night, hut_id) in _targets
