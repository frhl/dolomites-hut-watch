"""One serialised inventory check. Mac dispatches and scheduled backups share the same state."""

from __future__ import annotations

import datetime as dt
import os

from . import beds, nuvolau, state, tracker
from .notify import Notifier
from .redact import log, plog

# Allow for short dispatch jitter, while avoiding duplicate probes when triggers overlap.
BACKUP_GAP_MIN = 12


def peak(day: dt.date) -> bool:
    return dt.date(2026, 12, 15) <= day <= dt.date(2027, 2, 15)


def _ran_within(path, minutes: float) -> bool:
    ago = state.minutes_since(state.load(path).get("last_run"))
    return ago is not None and 0 <= ago < minutes


def send_tests(notifier: Notifier) -> None:
    """One ntfy push per alert type, plus one issue saying what was sent."""
    lag = "https://rifugiolagazuoi.com/EN/disponibilita.php"
    sent = {
        "ANNOUNCEMENT": notifier.ntfy(
            "TEST ANNOUNCEMENT: Nuvolau 2027 booking",
            'When: 15 gennaio 2027, ore 9:00. "Test: prenotazioni 2027 dal 15 gennaio alle ore 9:00"',
            priority=5, click=nuvolau.ANNOUNCE_PAGES[0], tags=["loudspeaker", "test_tube"]),
        "BEDS": notifier.ntfy(
            "TEST BEDS: Rifugio Lagazuoi 23 Jun 2027", "Test only: 2 dorm beds | Phone +39 340 719 5306",
            priority=4, click=lag, phone="+39 340 719 5306", tags=["bed", "test_tube"]),
    }
    notifier.telegram("TEST: hut monitor alerts (ANNOUNCEMENT, BEDS) work.")
    notifier.issue("TEST: cancellation watch alerts",
                   "Manual test run. ntfy pushes accepted by the server: "
                   + ", ".join(f"{k}={'yes' if v else 'NO'}" for k, v in sent.items())
                   + ("" if notifier.ntfy_topic else "\n\n**NTFY_TOPIC secret is not set.**"))
    log("test pushes:", sent)


def run(notifier: Notifier, test_alert: bool = False, schedule: str | None = None,
        only: set[str] | None = None, scope: str | None = None) -> int:
    """schedule: GitHub's cron string ($SCHEDULE) when started by GitHub's own (backup)
    schedule, empty otherwise. scope: "all" (default) or "nuvolau" ($SCOPE)."""
    schedule = (schedule if schedule is not None else os.environ.get("SCHEDULE", "")).strip()
    scope = (scope if scope is not None else os.environ.get("SCOPE", "")).strip() or "all"
    if test_alert:
        send_tests(notifier)
        return 0
    beds_due = scope != "nuvolau"
    nuv_due = not only or "nuvolau" in only
    now = state.now()
    dense = nuvolau.dense_until(now) if nuv_due else None
    if schedule or scope == "auto":
        if beds_due and _ran_within(beds.STATE_FILE, BACKUP_GAP_MIN):
            beds_due = False
            plog(f"skipped hut checks: backup schedule, last run under {BACKUP_GAP_MIN} min ago")
        gap = 1 if dense else (4 if peak(now.date()) else BACKUP_GAP_MIN)
        if nuv_due and _ran_within(nuvolau.STATE_FILE, gap):
            nuv_due = False
            plog(f"skipped Nuvolau checks: backup schedule, last run under {gap} min ago")
    rows = tracker.load_or_warn() if beds_due or nuv_due else []
    started = nuvolau.monotonic()
    any_nuv = nuvolau.run(notifier, rows=rows) if nuv_due else True
    if nuv_due and any_nuv:
        dense = nuvolau.dense_until(state.now())  # include notices first seen on this run
    any_beds = beds.run(notifier, only=only, rows=rows) if beds_due else True
    if dense and nuv_due and any_nuv and not only:
        # Use the same job, checkout and counters for all probes in the burst.
        elapsed = nuvolau.monotonic() - started
        if elapsed < 240:
            nuvolau.sleep(max(0, 60 - elapsed))
            remaining = (dense - state.now()).total_seconds()
            span = min(remaining, 300 - (nuvolau.monotonic() - started))
            if span > 0:
                nuvolau.dense(notifier, minutes=span / 60, rows=rows)
    if not any_beds and not any_nuv:
        log("No night left to watch.")
        if os.environ.get("GITHUB_OUTPUT"):
            with open(os.environ["GITHUB_OUTPUT"], "a") as f:
                f.write("all_done=true\n")
    for e in notifier.errors:
        log("ERROR:", e)
    return 1 if notifier.errors else 0
