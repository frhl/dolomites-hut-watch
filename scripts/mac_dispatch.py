#!/usr/bin/env python3
"""Mac wake-up trigger. No API key, hut data, or push topic passes through this script."""
from __future__ import annotations

import argparse
import datetime as dt
import json
import os
from pathlib import Path
import plistlib
import shutil
import subprocess
import sys

LABEL = "com.frhl.dolomites-hut-watch.dispatch"
ROOT = Path.home() / "Library"
PLIST = ROOT / "LaunchAgents" / f"{LABEL}.plist"
LOG = ROOT / "Logs" / "dolomites-dispatch.log"
STAMP = ROOT / "Application Support" / "hutwatch" / "dispatch.json"
REPO = "frhl/dolomites-hut-watch"
DOMAIN = f"gui/{os.getuid()}"


def due(now, stamps):
    """UTC buckets survive sleep and clock changes. No backfill on wake."""
    day = now.date()
    fast = 5 if dt.date(2026, 12, 15) <= day <= dt.date(2027, 2, 15) else 15
    for wf, period, stop in (("beds.yml", fast, dt.date(2027, 6, 24)),
                             ("pages.yml", 240, dt.date(2027, 6, 28))):
        if day > stop:
            continue
        # The heartbeat wakes at :03, :08, ... . Use the same offset for slow slots.
        slot = (int(now.timestamp()) // 60 - 3) // period
        if stamps.get(wf) != slot:
            yield wf, slot


def dispatch(gh, now, stamps, *, dry_run=False):
    failed = False
    for wf, slot in due(now, stamps):
        cmd = [gh, "workflow", "run", wf, "-R", REPO, "--ref", "main"]
        if wf == "beds.yml":
            cmd.extend(["-f", "scope=auto"])
        if dry_run:
            print(*cmd)
            continue
        try:
            subprocess.run(cmd, check=True, timeout=45, capture_output=True,
                           env={**os.environ, "GH_PROMPT_DISABLED": "1"})
        except (OSError, subprocess.SubprocessError) as err:
            print(now.isoformat(), wf, "dispatch failed", type(err).__name__, flush=True)
            failed = True
            continue
        stamps[wf] = slot
        STAMP.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        tmp = STAMP.with_suffix(".tmp")
        tmp.write_text(json.dumps(stamps))
        tmp.replace(STAMP)
        print(now.isoformat(), wf, "accepted", flush=True)
    return int(failed)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    modes = parser.add_mutually_exclusive_group()
    for arg in ("install", "uninstall", "dry-run"):
        modes.add_argument("--" + arg, action="store_true")
    args = parser.parse_args()
    if args.uninstall:
        subprocess.run(["launchctl", "bootout", f"{DOMAIN}/{LABEL}"], capture_output=True)
        PLIST.unlink(missing_ok=True)
        return 0
    gh = shutil.which("gh")
    if not gh:
        raise SystemExit("Install the GitHub CLI and sign in first")
    if args.install:
        subprocess.run([gh, "auth", "status", "--active"], check=True, capture_output=True)
        plist = {
            "Label": LABEL, "RunAtLoad": True, "ProcessType": "Background",
            "ProgramArguments": [sys.executable, "-I", str(Path(__file__).resolve())],
            "StartCalendarInterval": [{"Minute": m} for m in range(3, 60, 5)],
            "EnvironmentVariables": {"PATH": f"{Path(gh).parent}:/usr/bin:/bin:/usr/sbin:/sbin"},
            "StandardOutPath": str(LOG), "StandardErrorPath": str(LOG),
        }
        PLIST.parent.mkdir(parents=True, exist_ok=True)
        PLIST.write_bytes(plistlib.dumps(plist))
        subprocess.run(["plutil", "-lint", str(PLIST)], check=True)
        subprocess.run(["launchctl", "bootout", f"{DOMAIN}/{LABEL}"], capture_output=True)
        subprocess.run(["launchctl", "bootstrap", DOMAIN, str(PLIST)], check=True)
        return 0
    try:
        stamps = json.loads(STAMP.read_text())
    except (FileNotFoundError, ValueError):
        stamps = {}
    return dispatch(gh, dt.datetime.now(dt.timezone.utc), stamps, dry_run=args.dry_run)


if __name__ == "__main__":
    sys.exit(main())
