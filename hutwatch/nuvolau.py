"""Nuvolau inventory, release dates and a one-time request for manual verification."""

from __future__ import annotations

import datetime as dt
import importlib
import time
from dataclasses import replace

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
IT_FORM = "https://rifugionuvolau.it/modulo-di-prenotazione/"
BOOKING_INFO = "https://rifugionuvolau.it/en/booking/"
NIGHTS = [BedNight(dt.date(2027, 6, 24), [BedHut(HUT, ALIASES)]),
          BedNight(dt.date(2027, 6, 23), [BedHut(HUT, ALIASES)])]
# Homepages carry the "Prenotazioni 2027" block and the embedded Instagram feed (where
# last year's staged opening dates were announced); /dormire/ is the IT booking info page.
# The booking form itself is fetched by the OPENING check every run.
ANNOUNCE_PAGES: list[str] = [
    "https://rifugionuvolau.it/",
    "https://rifugionuvolau.it/en/",
    "https://rifugionuvolau.it/dormire/",
    BOOKING_INFO,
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


def check_announcements(st: dict, fetch, summary: list[str], night: dt.date) -> list[tuple[announcements.Notice, str]]:
    pages = st.setdefault("pages", {})
    candidates = []
    # Inspect the form pages we already requested, including any notice that
    # replaced the search form. Never fetch the same URL twice in a run.
    urls = [*ANNOUNCE_PAGES, HUT.booking_url]
    if st["opening"]["tried_italian"]:
        urls.append(IT_FORM)
    for url in urls:
        rec = pages.setdefault(url, {})
        try:
            ex = extract(fetch("GET", url).text())
            notices = announcements.notices(ex.sentences, night, allow_open=True)
            if not notices and len(ex.text) < 50 and url in ANNOUNCE_PAGES:
                raise http.FetchError("page returned almost no text")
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
    return candidates


def check_opening(st: dict, fetch) -> Hut:
    """Use the Italian booking form if the English view cannot be checked."""
    rec = st.setdefault("opening", {})
    alternative = replace(HUT, booking_url=IT_FORM, params={**HUT.params, "form_url": IT_FORM})
    for hut in (HUT, alternative):
        rec["tried_italian"] = hut is alternative
        try:
            form = _engine().fetch_form(fetch, _engine()._params(hut))
        except Exception as e:
            if hut is HUT:
                rec.pop("last_detail", None)
                rec.update(consecutive_failures=rec.get("consecutive_failures", 0) + 1,
                           last_error=str(e)[:500], form_enabled=None, form_url=None, failure_alerted=False)
            else:
                plog(f"checked Nuvolau booking form: FAIL ({reason(e)})")
            continue
        rec.update(consecutive_failures=0, failure_alerted=False, last_error=None, form_url=hut.booking_url,
                   form_enabled=form.enabled, last_detail="Search form enabled" if form.enabled else form.message)
        plog("checked Nuvolau booking form: ok")
        return hut
    return HUT


def manual_check(st: dict, fetch, night: dt.date) -> tuple[announcements.Notice, str] | None:
    """A positive signal on one side of the check. Never claim bookable beds."""
    rec = st["entries"].get(f"{night}/{HUT.id}", {})
    if rec.get("status") != Status.UNKNOWN.value:
        return None
    opening = st["opening"]
    if opening["form_enabled"]:
        if rec.get("last_known_status") == Status.FULL.value:
            return None  # a calendar outage after a known live search isn't an opening
        note = "The date search form is active, but I couldn't read the calendar. Check the hut now."
        return announcements.Notice("open", "", note), opening["form_url"]
    # The form could have been replaced entirely. A readable calendar can
    # independently show beds, but the normal BEDS alert still needs both.
    try:
        month = _engine().fetch_month(fetch, _engine()._params(HUT), night.year, night.month)
        if (month.free_total(night) or 0) >= GUESTS:
            note = "The calendar shows space for two, but I couldn't verify the form. Check the hut now."
            return announcements.Notice("open", "", note), BOOKING_INFO
    except http.FetchError:
        pass
    return None


# ---------------- dense probes around releases ----------------

DENSE_START = dt.datetime(2027, 1, 31, 21, 0, tzinfo=dt.timezone.utc)   # 22:00 Rome
DENSE_END = dt.datetime(2027, 2, 3, 0, 0, tzinfo=dt.timezone.utc)       # 01:00 Rome, 3 Feb
DENSE_INTERVAL_S = 60
monotonic = time.monotonic  # patched in tests


def dense_until(now: dt.datetime) -> dt.datetime | None:
    """Include announced release times, interpreted in the hut's local timezone."""
    end = DENSE_END if DENSE_START <= now < DENSE_END else None
    for key, notice in state.load(STATE_FILE).get("notices", {}).items():
        if not notice.get("time") or "/Nuvolau/" not in key:
            continue
        day = key.rsplit("/", 1)[-1]
        try:
            release = dt.datetime.fromisoformat(f"{day}T{notice['time']}").replace(tzinfo=state.ROME)
        except ValueError:
            continue
        until = release + dt.timedelta(minutes=20)
        if release - dt.timedelta(minutes=10) <= now < until:
            end = max(end or until, until)
    return end


def dense(notifier: Notifier, minutes: float | None = None, rows=...) -> int:
    """Bounded burst using the normal dated checks and their shared notification state."""
    now = state.now()
    if minutes is None:
        until = dense_until(now)
        if not until:
            plog("checked Nuvolau booking form: not in the dense window, nothing to do")
            return 0
        minutes = (until - now).total_seconds() / 60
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
    hut = check_opening(st, fetch)
    table = list(beds.TABLE_HEAD)
    entries = st.setdefault("entries", {})
    now = state.now()
    for n in active:
        bh = n.huts[0]
        beds.process_hut(entries, hut, n.night, beds.hut_phone(rows, n.night, bh),
                         lambda n=n: _engine().check(hut, n.night, GUESTS, fetch),
                         notifier, now, table)
    live = {f"{n.night}/{HUT.id}" for n in active}
    for k in list(entries):
        if k not in live:
            entries.pop(k)
    night = active[0].night
    found = any(e.get("status") == Status.AVAILABLE.value for e in entries.values())
    candidates = [] if inventory_only else check_announcements(st, fetch, summary, night)
    rec = entries.get(f"{night}/{HUT.id}", {})
    if rec.get("last_alert") or rec.get("status") == Status.FULL.value or rec.get("alert_pending"):
        candidates = [(n, url) for n, url in candidates if n.day != "open"]
    elif not found and (signal := manual_check(st, fetch, night)):
        candidates.append(signal)
    announcements.send(st, notifier, "Nuvolau", night, candidates, suppress=found,
                       open_title=f"Check Nuvolau · {night:%d %b %Y}")
    st["last_run"] = state.iso(now)
    state.save(STATE_FILE, st)
    beds.write_summary("Nuvolau", summary + [""] + table)
    return True
