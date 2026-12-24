"""Track manual-booking huts. Preserve page changes privately and only push explicit releases."""

from __future__ import annotations

import os
import urllib.parse

from . import announcements, detect, http, plan, state, tracker
from .extract import extract
from .notify import Notifier
from .redact import log, plog, reason
from .pagewatch_config import EMAIL_BODY, EMAIL_SUBJECT, HUTS, PAGES, STOP_AFTER, hut

STATE_FILE = state.STATE_DIR / "pages.json"


def mailto_link(to: str) -> str:
    return f"mailto:{to}?" + urllib.parse.urlencode(
        {"subject": EMAIL_SUBJECT, "body": EMAIL_BODY}, quote_via=urllib.parse.quote)


def booking_email(to: str) -> str:
    mailto = mailto_link(to)
    return (
        "### Booking email (send it yourself)\n\n"
        f"**To:** {to}  \n**Subject:** {EMAIL_SUBJECT}\n\n"
        f"```text\n{EMAIL_BODY}\n```\n\n"
        f"[Open in mail app]({mailto})\n"
    )


# GitHub's own cron is a backup for the external trigger; it skips a run if one happened
# this recently (the external trigger runs every 4 h; GitHub's cron arrives hours late).
BACKUP_GAP_MIN = 210


def run(notifier: Notifier, test_alert: bool = False, schedule: str | None = None) -> int:
    today = state.today_rome()
    if today > STOP_AFTER:
        log(f"{today} is after {STOP_AFTER}: page watch finished, doing nothing.")
        return 0
    schedule = (schedule if schedule is not None else os.environ.get("SCHEDULE", "")).strip()
    if schedule and not test_alert and os.environ.get("FORCE_PAGES") != "true":
        ago = state.minutes_since((state.load(STATE_FILE).get("last_run") or {}).get("at"))
        if ago is not None and 0 <= ago < BACKUP_GAP_MIN:
            plog(f"skipped page checks: backup schedule, last run under {BACKUP_GAP_MIN} min ago")
            return 0

    if test_alert:
        h = HUTS[0]
        notifier.ntfy("TEST: page watch alert", "Test push from the page watch (OPEN alerts look like this).",
                      priority=4, click=PAGES[0].url, tags=["tada", "test_tube"],
                      extra_actions=[{"action": "view", "label": "Email hut", "url": mailto_link(h.email_to)}])
        notifier.issue("TEST: page watch alert",
                       "Test alert from the page watch (manual run). If you got this, issue "
                       "alerts work.\n\n" + booking_email(h.email_to))
        notifier.telegram("TEST: hut page watch alert works.")
        return 0

    rows = tracker.load_or_warn()
    st = state.load(STATE_FILE)
    pages_st: dict = st.setdefault("pages", {})
    t = state.iso(state.now())
    summary: list[str] = []
    candidates: dict[str, list] = {}
    for page in PAGES:
        h = hut(page.hut)
        if (today > h.night or not plan.wants(h.night, h.id)
                or (rows is not None and tracker.night_booked(rows, h.night))):
            pages_st.pop(page.id, None)
            plog(f"checked {page.id}: not checked (night no longer watched)")
            continue
        rec = pages_st.setdefault(page.id, {})
        rec.update(url=page.url, last_checked=t)
        try:
            resp = http.request("GET", page.url)
            ex = extract(resp.text())
            if len(ex.text) < 50:
                raise http.FetchError("page returned almost no text")
            notices = announcements.notices(ex.sentences, h.night, allow_open=True)
        except Exception as e:
            count = rec.get("consecutive_failures", 0) + 1
            rec.update(last_status=f"error: {e}", consecutive_failures=count)
            summary.append(f"{page.id}: FAIL ({count}x) {e}")
            plog(f"checked {page.id}: FAIL ({reason(e)})")
            continue
        relevant = detect.relevant_sentences(ex.sentences)
        digest = detect.digest(relevant)
        if rec.get("hash") and rec["hash"] != digest:
            rec["last_changed"] = t
        rec.update(last_status=f"ok (HTTP {resp.status})", last_success=t, consecutive_failures=0,
                   hash=digest, sentences=relevant, widget_markers=ex.widget_markers,
                   open_matches=[n.text for n in notices], failure_alerted=False)
        candidates.setdefault(h.id, []).extend((n, page.url) for n in notices)
        summary.append(f"{page.id}: ok, {len(notices)} booking notices")
        plog(f"checked {page.id}: ok")
    for hid, items in candidates.items():
        h = hut(hid)
        extra = ([{"action": "view", "label": "Email hut", "url": mailto_link(h.email_to)}]
                 if h.email_to else None)
        announcements.send(st, notifier, h.name, h.night, items, extra_actions=extra)

    st["last_run"] = {"at": t, "summary": summary}
    state.save(STATE_FILE, st)
    log("\n".join(summary))
    for e in notifier.errors:
        log("ERROR:", e)
    return 1 if notifier.errors else 0
