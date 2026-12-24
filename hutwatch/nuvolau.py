"""Nuvolau watch. Only exact-night inventory and concrete release dates reach the phone."""

from __future__ import annotations

import datetime as dt
import importlib
import time

from . import announcements, beds, detect, http, state, tracker
from .beds_config import GUESTS, BedHut, BedNight
from .engines.base import Hut, Status
from .extract import extract
from .notify import Notifier
from .redact import plog, reason

STATE_FILE = state.STATE_DIR / "nuvolau.json"
# VikBooking (WordPress plugin) on the hut's own site; see STATUS.md.
HUT = Hut(id="nuvolau", name="Rifugio Nuvolau", engine="nuvolau",
          booking_url="https://rifugionuvolau.it/en/booking-form/",
          params={"form_url": "https://rifugionuvolau.it/en/booking-form/",
                  "availability_url": "https://rifugionuvolau.it/en/availability/",
                  "room_ids": [4, 6, 8, 5, 7],
                  "room_units": {"4": 3, "6": 4, "8": 4, "5": 5, "7": 8},
                  "probe_month": "2027-06"},
          phone="+39 0436 867938", email="info@rifugionuvolau.it")
ALIASES = ["Nuvolau"]
NIGHTS = [BedNight(dt.date(2027, 6, 24), [BedHut(HUT, ALIASES)]),
          BedNight(dt.date(2027, 6, 23), [BedHut(HUT, ALIASES)])]
# Homepages carry the "Prenotazioni 2027" block and the embedded Instagram feed (where
# last year's staged opening dates were announced); /dormire/ is the IT booking info page.
# The booking form itself is fetched by the OPENING check every run.
ANNOUNCE_PAGES: list[str] = [
    "https://rifugionuvolau.it/",
    "https://rifugionuvolau.it/en/",
    "https://rifugionuvolau.it/dormire/",
]

sleep = time.sleep  # patched in tests


def _engine():
    return importlib.import_module(f"hutwatch.engines.{HUT.engine}")


def _memo_fetch():
    """One request per distinct URL+params per run (form and calendar are shared by the
    OPENING check and both nights' BEDS checks). Errors are cached too: no retries."""
    cache: dict = {}

    def fetch(method, url, **kw):
        key = (method.upper(), url, repr(sorted((k, repr(v)) for k, v in kw.items())))
        if key not in cache:
            try:
                cache[key] = http.request(method, url, **kw)
            except Exception as e:  # noqa: BLE001
                cache[key] = e
        if isinstance(cache[key], Exception):
            raise cache[key]
        return cache[key]
    return fetch


def check_announcements(st: dict, notifier: Notifier, summary: list[str], night: dt.date,
                        suppress: bool) -> None:
    pages = st.setdefault("pages", {})
    candidates = []
    for url in ANNOUNCE_PAGES:
        rec = pages.setdefault(url, {})
        try:
            ex = extract(http.request("GET", url).text())
            if len(ex.text) < 50:
                raise http.FetchError("page returned almost no text")
            notices = announcements.notices(ex.sentences, night, allow_open=False)
        except Exception as e:
            rec.update(consecutive_failures=rec.get("consecutive_failures", 0) + 1, last_error=str(e)[:500])
            summary.append(f"announce {url}: ERROR {e}")
            plog(f"checked Nuvolau page {url}: FAIL ({reason(e)})")
            continue
        relevant = detect.relevant_sentences(ex.sentences)
        rec.update(consecutive_failures=0, failure_alerted=False, last_error=None,
                   hash=detect.digest(relevant), sentences=relevant, matches=[n.text for n in notices])
        candidates.extend((n, url) for n in notices)
        summary.append(f"announce {url}: ok, {len(notices)} booking notices")
        plog(f"checked Nuvolau page {url}: ok")
    announcements.send(st, notifier, "Nuvolau", night, candidates, suppress=suppress)


def check_opening(st: dict, fetch) -> None:
    """Diagnostic only. A working search form says nothing about a specific stay."""
    rec = st.setdefault("opening", {})
    try:
        form = _engine().fetch_form(fetch, _engine()._params(HUT))
    except Exception as e:
        rec.pop("last_detail", None)
        rec.update(consecutive_failures=rec.get("consecutive_failures", 0) + 1,
                   last_error=str(e)[:500], form_enabled=None, failure_alerted=False)
        plog(f"checked Nuvolau booking form: FAIL ({reason(e)})")
    else:
        rec.update(consecutive_failures=0, failure_alerted=False, last_error=None,
                   form_enabled=form.enabled, last_detail="Search form enabled" if form.enabled else form.message)
        plog("checked Nuvolau booking form: ok")


# ---------------- dense probe around 1 February ----------------

DENSE_START = dt.datetime(2027, 1, 31, 21, 0, tzinfo=dt.timezone.utc)   # 22:00 Rome
DENSE_END = dt.datetime(2027, 2, 3, 0, 0, tzinfo=dt.timezone.utc)       # 01:00 Rome, 3 Feb
DENSE_INTERVAL_S = 60
monotonic = time.monotonic  # patched in tests


def dense(notifier: Notifier, minutes: float | None = None, rows=...) -> int:
    """Bounded burst using the normal dated checks and their shared notification state."""
    now = state.now()
    if minutes is None:
        if not DENSE_START <= now < DENSE_END:
            plog("checked Nuvolau booking form: not in the dense window, nothing to do")
            return 0
        minutes = (DENSE_END - now).total_seconds() / 60
    end = monotonic() + min(minutes, 5) * 60
    while True:
        start = monotonic()
        if not run(notifier, rows=rows, inventory_only=True) or start + DENSE_INTERVAL_S >= end:
            break
        sleep(max(0, start + DENSE_INTERVAL_S - monotonic()))
        if monotonic() >= end:
            break
    return 0


def run(notifier: Notifier, rows=..., *, inventory_only=False) -> bool:
    """Returns True while at least one Nuvolau night is still being watched."""
    today = state.today_rome()
    if rows is ...:
        rows = tracker.load_or_warn()
    active, summary = beds.active_nights(NIGHTS, rows, today)
    if not active:
        beds.write_summary("Nuvolau", summary + ["Nuvolau: no active night, nothing checked"])
        plog("checked Nuvolau: no Nuvolau night left, nothing to do")
        return False
    st = state.load(STATE_FILE)
    fetch = _memo_fetch()
    check_opening(st, fetch)
    table = list(beds.TABLE_HEAD)
    entries = st.setdefault("entries", {})
    now = state.now()
    for n in active:
        bh = n.huts[0]
        beds.process_hut(entries, bh.hut, n.night, beds.hut_phone(rows, n.night, bh),
                         lambda n=n: _engine().check(HUT, n.night, GUESTS, fetch),
                         notifier, now, table)
    live = {f"{n.night}/{HUT.id}" for n in active}
    for k in list(entries):
        if k not in live:
            entries.pop(k)
    if not inventory_only:
        found = any(e.get("status") == Status.AVAILABLE.value for e in entries.values())
        check_announcements(st, notifier, summary, active[0].night, suppress=found)
    st["last_run"] = state.iso(now)
    state.save(STATE_FILE, st)
    beds.write_summary("Nuvolau", summary + [""] + table)
    return True
