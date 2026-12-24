"""Private selection, notification eligibility and independent scheduling controls."""
import datetime as dt
import json
import os
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from hutwatch import announcements, beds, fast, http, nuvolau, plan, state, status, tracker
from hutwatch.engines import nuvolau as engine
from hutwatch.notify import Notifier
from scripts import mac_dispatch
from tests.test_engine_nuvolau import FORM_ON, JUNE_BEDS, HUT, JUN24, FakeFetch, resp
from tests.test_nuvolau import Recorder


class Eligibility(unittest.TestCase):
    def setUp(self):
        p = mock.patch.object(state, "today_rome", return_value=dt.date(2026, 12, 24))
        p.start()
        self.addCleanup(p.stop)

    def test_release(self):
        for text, day, hour in [
            ("Prenotazioni 2027 dal 1 febbraio alle ore 9.30", "2027-02-01", "09:30"),
            ("2027 bookings open January 12th at 9 am", "2027-01-12", "09:00"),
            ("Bookings for June 20–30 open February 1 at 9 am.", "2027-02-01", "09:00"),
            ("Reservations for 20-30 June 2027 open on 1 February at 9:00.", "2027-02-01", "09:00"),
            ("Prenotazioni 2027, dal 20 al 30 giugno: apertura il 1 febbraio alle ore 9:00", "2027-02-01", "09:00"),
            ("Prenotabile dal 01/03/2027", "2027-03-01", ""),
            ("2027 reservations open on February 2 at 3 pm", "2027-02-02", "15:00"),
            ("Prenotazioni non ancora aperte: apertura il 10 gennaio ore 8.30", "2027-01-10", "08:30"),
        ]:
            with self.subTest(text=text):
                self.assertEqual([(n.day, n.time) for n in announcements.notices(
                    [text], JUN24, allow_open=False)], [(day, hour)])

    def test_no_false_opening(self):
        for text in [
            "Are bookings for 2027 open?", "When are bookings for 2027 open?",
            "Bookings for 2027 open in January", "Bookings for July 2027 are open!",
            "Bookings for June 2027 open in January", "Bookings for June 2027 open at 9 am",
            "Bookings for June 25, 2027 are now open", "Bookings for June 25–30 2027 are open",
            "Prenotazioni per giugno 2027 non sono ancora aperte",
            "Bookings for 2027 are open only from next week", "Bookings are now open for winter 2026",
            "Reservations for summer 2027 open later this month.",
            "Reservations for summer 2027 open at the beginning of January",
            "2027 reservations: possible starting January 2027 on our website",
            "Apertura/Open: 20 giugno 2027", "Apertura prevista dal 20 giugno al 20 settembre 2027",
            "Bookings for 2027 not yet open", "Bookings for 2027 open soon",
            "2026 bookings open on January 10th", "Bookings open on February 31 2027",
            "Restaurant reservations open January 12", "Open 2027. Book now!",
            "Bookings for 2027 do not open on January 10", "Reservations closed 2027",
            "We are fully booked in summer 2027", "Bookings for August 2027 open on January 12",
            "Bookings for July open on February 1", "Prenotazioni del ristorante aperte per il 2027",
            "Bookings open December 1, 2026", "2027 bookings open on July 1, 2027",
            "Bookings for 2027 open later this year.", "Bookings for 2027 open tomorrow.",
            "Bookings for 2027 open in the coming weeks.", "Bookings for 2027 are not available from January 15.",
            "Bookings for June 25–30 open February 1 at 9 am.",
            "Prenotazioni 2027, dal 25 al 30 giugno: apertura il 1 febbraio alle ore 9:00",
            "Booking 2027 is not yet possible. Opening from June 20.",
            "Bookings for 2027 will open later", "Bookings open for stays from 20 June 2027",
        ]:
            with self.subTest(text=text):
                self.assertEqual(announcements.notices([text], JUN24, allow_open=True), [])

    def test_undated_open_requires_current_booking_statement(self):
        for text in ["Prenotazioni 2027: aperte!", "Bookings for June 2027 are now open.",
                     "Bookings are now open for 20-30 June 2027", "2027 reservations: now available on our website",
                     "Reservations for June 20–30 2027 are now open", "Prenotazioni per il 24 giugno 2027 aperte",
                     "We are now taking summer 2027 bookings", "2027 reservations: now open",
                     "Sono aperte le prenotazioni per la stagione 2027"]:
            with self.subTest(text=text):
                self.assertEqual([n.day for n in announcements.notices([text], JUN24, allow_open=True)], ["open"])
                self.assertEqual(announcements.notices([text], JUN24, allow_open=False), [])

    def test_bilingual_dedupe_then_retry(self):
        r, st = Recorder(), {}
        items = []
        for text in ("Prenotazioni 2027 dal 1 febbraio alle ore 9",
                     "2027 bookings open on February 1 at 9 am"):
            items.extend((n, "https://example.org") for n in announcements.notices(
                [text], JUN24, allow_open=False))
        with mock.patch.object(r, "ntfy", return_value=False) as failing:
            announcements.send(st, r, "Nuvolau", JUN24, items)
            self.assertEqual(failing.call_count, 1)
        for group in (items, list(reversed(items)), items[:1]):
            announcements.send(st, r, "Nuvolau", JUN24, group)
        self.assertEqual(len(r.pushes), 1)
        self.assertIn("unverified", r.pushes[0][3])

    def test_plan_subset_booked_date_and_bad_hut(self):
        with tempfile.TemporaryDirectory() as d, mock.patch.object(plan, "_targets", None), \
                mock.patch.object(plan, "announcements", False):
            p = Path(d) / "watch.json"
            p.write_text(json.dumps({"targets": {str(JUN24): ["nuvolau"]}, "announcements": False}))
            plan.configure(p)
            active, _ = beds.active_nights(nuvolau.NIGHTS, [], JUN24 - dt.timedelta(days=10))
            self.assertEqual([n.night for n in active], [JUN24])
            rows = [tracker.Row(JUN24, "Rifugio Nuvolau", "Booked", None, None)]
            self.assertEqual(beds.active_nights(nuvolau.NIGHTS, rows, JUN24)[0], [])
            self.assertNotIn("24 Jun 2027", status.render())
            self.assertNotIn("Rifugio Nuvolau", status.render())
            r = Recorder()
            announcements.send({}, r, "Nuvolau", JUN24, [(announcements.Notice("open", "", "sample"), "url")])
            self.assertFalse(r.pushes)
            p.write_text(json.dumps({"targets": {str(JUN24): ["unknown"]}, "announcements": True}))
            with self.assertRaises(ValueError):
                plan.configure(p)

    def test_bad_inventory_and_incomplete_form_cannot_alert(self):
        with self.assertRaises(http.FetchError):
            engine.parse_form('<div class="wrap plugin-container"><div class="vbdivsearch vbo-search-mainview"></div></div>')
        page = JUNE_BEDS().text()
        for bad in [page.replace('vbo-av-table-4"', 'vbo-av-table-7"'),
                    page.replace('vbo-av-table-4"', 'other"'),
                    page.replace('data-units-left="2"', 'data-units-left="22"')]:
            self.assertNotEqual(bad, page)
            with self.assertRaises(http.FetchError):
                engine.check(HUT, JUN24, 2, FakeFetch(FORM_ON(), resp(body=bad.encode())))

    def test_delivery_requires_ack(self):
        with mock.patch.dict(os.environ, {"NTFY_TOPIC": "test-not-a-topic", "HUTWATCH_ISSUES": "off"}):
            notifier = Notifier()
            for payload, expected in [({}, False), ({"topic": "wrong", "id": "id"}, False),
                                      ({"topic": notifier.ntfy_topic, "id": "ok"}, True)]:
                with mock.patch.object(http, "request", return_value=resp(body=json.dumps(payload).encode())):
                    self.assertEqual(notifier.ntfy("Test", "No real delivery"), expected)


class Dispatch(unittest.TestCase):
    def test_daily_counts_and_end(self):
        for day, expected in [(dt.date(2026, 12, 14), 96), (dt.date(2026, 12, 15), 288),
                              (dt.date(2027, 2, 15), 288), (dt.date(2027, 2, 16), 96),
                              (dt.date(2027, 6, 25), 0), (dt.date(2027, 6, 29), 0)]:
            now = dt.datetime.combine(day, dt.time(0, 3), tzinfo=dt.timezone.utc)
            counts = {"beds.yml": 0, "pages.yml": 0}
            stamps = {}
            for m in range(0, 1440, 5):
                for wf, slot in mac_dispatch.due(now + dt.timedelta(minutes=m), stamps):
                    stamps[wf] = slot
                    counts[wf] += 1
            self.assertEqual(counts["beds.yml"], expected)
            self.assertEqual(counts["pages.yml"], 6 if day <= dt.date(2027, 6, 28) else 0)

    def test_wake_no_backfill_no_duplicate_and_failed_dispatch_retries(self):
        now = dt.datetime(2027, 1, 1, 8, 3, tzinfo=dt.timezone.utc)
        with tempfile.TemporaryDirectory() as d, mock.patch.object(mac_dispatch, "STAMP", Path(d)/"last"), \
                mock.patch.object(subprocess, "run") as call:
            stamps = {}
            call.side_effect = [OSError(), None, None]
            self.assertEqual(mac_dispatch.dispatch("gh", now, stamps), 1)
            self.assertEqual(mac_dispatch.dispatch("gh", now, stamps), 0)
            self.assertEqual(mac_dispatch.dispatch("gh", now, stamps), 0)
            self.assertEqual(call.call_count, 3)
            self.assertEqual(len(list(mac_dispatch.due(now + dt.timedelta(days=2), stamps))), 2)

    def test_auto_scope_does_not_skip_the_next_five_minute_tick(self):
        now = dt.datetime(2027, 1, 1, 8, 3, tzinfo=dt.timezone.utc)
        with mock.patch.object(state, "now", return_value=now), mock.patch.object(
                state, "load", return_value={"last_run": (now - dt.timedelta(minutes=5)).isoformat()}), \
                mock.patch.object(tracker, "load_or_warn", return_value=[]), \
                mock.patch.object(nuvolau, "run") as nuv, mock.patch.object(beds, "run") as other:
            fast.run(Recorder(), scope="auto")
            nuv.assert_called_once()
            other.assert_not_called()


class StatusSnapshot(unittest.TestCase):
    def test_private_status_has_freshness_and_no_raw_site_content(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            with mock.patch.object(state, "STATE_DIR", root), \
                    mock.patch.object(nuvolau, "STATE_FILE", root / "n.json"), \
                    mock.patch.object(beds, "STATE_FILE", root / "b.json"):
                st = {"last_run": "2027-01-03T10:00:00+00:00", "entries": {
                    "2027-06-24/nuvolau": {"last_error": "under maintenance SECRET", "status": "available"}}}
                state.save(nuvolau.STATE_FILE, st)
                status.write_private_inventory()
                text = (root / "README.md").read_text()
                self.assertIn("site maintenance", text)
                self.assertIn("2027-01-03 10:00", text)
                self.assertNotIn("SECRET", text)
                self.assertNotIn("Space for two reported", text)
                self.assertNotIn("site maintenance", status.render())
