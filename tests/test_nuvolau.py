"""Nuvolau runner: ANNOUNCEMENT / OPENING / BEDS logic with a fake engine and fake pages.
(The real engine's request/parse is tested in test_engine_nuvolau.py.)"""

import datetime as dt
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from hutwatch import detect, fast, http, nuvolau, plan, tracker, state
from tests.test_engine_nuvolau import FORM_ON, FORM_OFF, JUNE_CLOSED, JUNE_BEDS, resp

T0 = dt.datetime(2027, 1, 10, 8, 0, tzinfo=dt.timezone.utc)
PAGE = "https://example.org/nuvolau"


class Recorder:
    issues_on = True

    def __init__(self):
        self.issues, self.pushes, self.errors = [], [], []
        self.repo, self.ntfy_topic, self.tg_token, self.tg_chat = "me/repo", "t", "", ""

    def issue(self, title, body, comment_only=False):
        self.issues.append(title)

    def issue_exists(self, title):
        return False

    def ntfy(self, title, message, priority=4, click=None, phone=None, tags=None, **kw):
        self.pushes.append((title, priority, click, message))
        self.delays = getattr(self, "delays", []) + [kw.get("delay")]
        return True

    def telegram(self, text):
        pass


class Announcement(unittest.TestCase):
    def test_positive_with_date_and_time(self):
        s = ["Le prenotazioni per la stagione 2027 apriranno il 15 gennaio 2027 alle ore 9:00."]
        self.assertEqual(detect.announcement_matches(s), s)
        self.assertEqual(detect.when_mentions(s[0]), ["15 gennaio 2027", "alle ore 9:00"])

    def test_positive_english(self):
        s = ["Booking for summer 2027 opens on January 12th at 10 am."]
        self.assertEqual(detect.announcement_matches(s), s)

    def test_split_across_sentences(self):
        s = ["Prenotazioni 2027 a breve.", "Data: 10 gennaio ore 9."]
        self.assertEqual(detect.announcement_matches(s), ["Prenotazioni 2027 a breve. Data: 10 gennaio ore 9."])

    def test_negative_without_date(self):
        self.assertEqual(detect.announcement_matches(["Prenotazioni 2027 non ancora aperte."]), [])

    def test_negative_with_date_still_fires(self):
        s = ["Prenotazioni 2027 non ancora aperte: apertura il 10 gennaio ore 8.30"]
        self.assertEqual(detect.announcement_matches(s), s)

    def test_null_2026_page(self):
        s = ["Rifugio aperto dal 20 giugno 2026.", "Prenota ora!", "Contatti"]
        self.assertEqual(detect.announcement_matches(s), [])


class Runner(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.now = T0
        self.form, self.month = FORM_OFF(), JUNE_CLOSED()
        self.text = "2027 reservations: possible starting January 2027 on our website"
        self.rows = []
        self.calls = []
        self.clock = 0
        for p in [
            mock.patch.object(nuvolau, "STATE_FILE", Path(tmp.name) / "nuvolau.json"),
            mock.patch.object(nuvolau, "ANNOUNCE_PAGES", [PAGE]),
            mock.patch.object(nuvolau, "sleep", self.advance),
            mock.patch.object(nuvolau, "monotonic", lambda: self.clock),
            mock.patch.object(state, "now", lambda: self.now),
            mock.patch.object(state, "today_rome", lambda: self.now.date()),
            mock.patch.object(http, "request", self.request),
        ]:
            p.start()
            self.addCleanup(p.stop)

    def advance(self, seconds):
        self.now += dt.timedelta(seconds=seconds)
        self.clock += seconds

    def request(self, method, url, **kw):
        self.assertEqual(method, "GET")
        self.calls.append(url)
        if url == PAGE:
            return resp(body=("<p>" + self.text + "</p>" + "x"*80).encode())
        if url == nuvolau.IT_FORM:
            result = getattr(self, "italian", self.form)
        else:
            result = self.form if url == nuvolau.HUT.booking_url else self.month
        if isinstance(result, Exception):
            raise result
        return result

    def step(self, r=None):
        self.advance(300)
        r = r or Recorder()
        nuvolau.run(r, rows=self.rows)
        return r.pushes

    def test_closed_full_single_bed_and_outage_after_full_all_quiet(self):
        self.assertEqual(self.step(), [])
        self.form = FORM_ON()
        self.assertEqual(self.step(), [])
        self.month = JUNE_BEDS()
        self.rows = [tracker.Row(dt.date(2027, 6, 24), "Hotel", "Booked", None, None)]
        self.assertEqual(self.step(), [])  # 23rd has a single bed
        self.month = http.FetchError("HTTP 503")
        for _ in range(4):
            self.assertEqual(self.step(), [])
        self.rows = []
        self.month = JUNE_BEDS()
        self.form = FORM_OFF()
        self.assertEqual(self.step(), [])

    def test_one_manual_check_then_independent_beds_in_dense_and_normal(self):
        self.assertEqual(self.step(), [])
        self.form, self.month = FORM_ON(), http.FetchError("HTTP 503")
        r = Recorder()
        nuvolau.dense(r, minutes=3, rows=[])
        self.assertEqual([p[0] for p in r.pushes], ["Check Nuvolau · 24 Jun 2027"])
        self.assertIn("unverified", r.pushes[0][3])
        self.assertEqual(r.pushes[0][2], nuvolau.HUT.booking_url)
        self.text = "Reservations for summer 2027 are now open!"
        self.assertEqual(self.step(), [])
        self.month = JUNE_BEDS()
        self.assertEqual([p[0] for p in self.step()], ["BEDS: Rifugio Nuvolau 24 Jun 2027"])
        self.assertEqual(self.step(), [])

    def test_two_beds_with_unrecognised_form_then_recovery(self):
        self.form = resp(body=b"<h1>New booking system</h1>")
        self.assertEqual(self.step(), [])
        self.month = JUNE_BEDS()
        alert, = self.step()
        self.assertEqual(alert[0], "Check Nuvolau · 24 Jun 2027")
        self.assertEqual(alert[2], nuvolau.BOOKING_INFO)
        self.assertIn("calendar shows space for two", alert[3])
        self.assertEqual(self.step(), [])
        self.form = FORM_ON()
        self.assertEqual([p[0] for p in self.step()], ["BEDS: Rifugio Nuvolau 24 Jun 2027"])

    def test_fallback_to_italian_when_english_breaks(self):
        self.form, self.italian, self.month = http.FetchError("timeout"), FORM_ON(), JUNE_BEDS()
        alert, = self.step()
        self.assertEqual(alert[0], "BEDS: Rifugio Nuvolau 24 Jun 2027")
        self.assertEqual(alert[2], nuvolau.IT_FORM)
        self.assertEqual(self.calls.count(nuvolau.IT_FORM), 1)
        self.form = FORM_ON()
        self.assertEqual(self.step(), [])
        self.assertEqual(self.calls.count(nuvolau.IT_FORM), 1)

    def test_official_open_notice_has_shared_dedupe_and_retry(self):
        self.text = "Prenotazioni 2027: sono aperte!"
        r = Recorder()
        with mock.patch.object(plan, "announcements", False):
            self.assertEqual(self.step(), [])
        with mock.patch.object(r, "ntfy", return_value=False) as failing:
            self.step(r)
            self.assertEqual(failing.call_count, 1)
        alert, = self.step()
        self.assertEqual(alert[0], "Check Nuvolau · 24 Jun 2027")
        self.assertIn("unverified", alert[3])
        self.assertIn(self.text, alert[3])
        self.text = "Bookings for June 2027 are now open."
        self.assertEqual(self.step(), [])
        self.form, self.month = FORM_ON(), http.FetchError("timeout")
        self.assertEqual(self.step(), [])

    def test_replacement_notice_on_form_itself(self):
        self.form = resp(body=b"<h1>Bookings for 2027 are now open!</h1>")
        alert, = self.step()
        self.assertEqual(alert[0], "Check Nuvolau · 24 Jun 2027")
        self.assertEqual(alert[2], nuvolau.HUT.booking_url)
        self.assertEqual(self.calls.count(nuvolau.HUT.booking_url), 1)

    def test_open_statement_with_known_full_or_after_beds_stays_quiet(self):
        self.form = FORM_ON()
        self.text = "Bookings for summer 2027 are open!"
        self.assertEqual(self.step(), [])
        self.month = JUNE_BEDS()
        self.assertEqual([p[0] for p in self.step()], ["BEDS: Rifugio Nuvolau 24 Jun 2027"])
        self.month = http.FetchError("timeout")
        self.assertEqual(self.step(), [])

    def test_maintenance_then_recovery(self):
        self.step()
        self.form = resp(body=b"<h1>Come back in a few minutes, I am working to improve this system</h1>")
        self.calls.clear()
        for _ in range(4):
            self.assertEqual(self.step(), [])
        for url in (nuvolau.HUT.booking_url, nuvolau.IT_FORM, nuvolau.HUT.params["availability_url"], PAGE):
            self.assertEqual(self.calls.count(url), 4)
        st = state.load(nuvolau.STATE_FILE)
        self.assertIsNone(st["opening"]["form_enabled"])
        for rec in st["entries"].values():
            self.assertEqual(rec["consecutive_failures"], 4)
            self.assertIn("maintenance", rec["last_error"])
            self.assertEqual(rec["status"], "unknown")
        self.form, self.month = FORM_ON(), JUNE_BEDS()
        self.assertEqual([p[0] for p in self.step()], ["BEDS: Rifugio Nuvolau 24 Jun 2027"])

    def test_real_engine_one_push_per_transition_and_one_get_per_url(self):
        self.form, self.month = FORM_ON(), JUNE_BEDS()
        self.text = "Bookings for 2027 open on January 15 at 10 am."
        pushes = self.step()
        self.assertEqual(len(self.calls), 3)
        self.assertEqual(len(pushes), 1)
        self.assertEqual(pushes[0][0:2], ("BEDS: Rifugio Nuvolau 24 Jun 2027", 5))
        self.assertIn("24 Jun to 25 Jun 2027, 2 guests", pushes[0][3])
        self.advance(10800)
        self.assertEqual(self.step(), [])
        self.form = http.FetchError("timeout")
        for _ in range(3):
            self.assertEqual(self.step(), [])
        self.form = FORM_ON()
        self.assertEqual(self.step(), [])
        self.month = JUNE_CLOSED()
        self.assertEqual(self.step(), [])
        self.month = JUNE_BEDS()
        self.assertEqual(len(self.step()), 1)

    def test_failure_does_not_consume_a_bed_alert(self):
        self.form, self.month = FORM_ON(), JUNE_BEDS()
        r = Recorder()
        r.ntfy = mock.Mock(return_value=False)
        self.step(r)
        self.assertEqual(r.ntfy.call_count, 1)
        key = "2027-06-24/nuvolau"
        rec = state.load(nuvolau.STATE_FILE)["entries"][key]
        self.assertTrue(rec["alert_pending"])
        self.assertEqual(rec["status"], "available")
        self.assertNotIn("last_alert", rec)
        self.assertEqual(len(self.step()), 1)
        self.assertNotIn("alert_pending", state.load(nuvolau.STATE_FILE)["entries"][key])
        self.assertEqual(self.step(), [])

    def test_expired_offer_is_not_replayed_after_a_delivery_failure(self):
        self.form, self.month = FORM_ON(), JUNE_BEDS()
        r = Recorder()
        r.ntfy = mock.Mock(return_value=False)
        self.step(r)
        self.month = http.FetchError("HTTP 503")
        self.assertEqual(self.step(), [])
        self.month = JUNE_CLOSED()
        self.assertEqual(self.step(), [])
        rec = state.load(nuvolau.STATE_FILE)["entries"]["2027-06-24/nuvolau"]
        self.assertNotIn("alert_pending", rec)
        self.assertEqual(rec["status"], "full")

    def test_announcement_date_only_and_translation(self):
        self.assertEqual(self.step(), [])
        self.text = "Le prenotazioni per il 2027 apriranno il 15 gennaio 2027 alle ore 9:00."
        self.assertEqual([p[0] for p in self.step()], ["Nuvolau booking date · 2027-01-15 at 09:00"])
        self.text = "Bookings for 2027 open on January 15 at 9 am."
        self.assertEqual(self.step(), [])
        self.text = "Bookings for 2027 open on January 15 at 10 am."
        self.assertEqual(len(self.step()), 1)

    def test_both_nights_booked_stop(self):
        self.rows = [tracker.Row(n.night, "Hotel", "Booked", None, None) for n in nuvolau.NIGHTS]
        self.assertFalse(nuvolau.run(Recorder(), rows=self.rows))
        self.assertEqual(self.calls, [])

    def test_dense_reuses_beds_logic_and_persisted_history(self):
        self.form = FORM_ON()
        r = Recorder()
        nuvolau.dense(r, rows=[])
        self.assertEqual(self.calls, [])
        self.now = nuvolau.DENSE_START
        nuvolau.dense(r, rows=[])
        self.assertEqual(self.calls.count(nuvolau.HUT.booking_url), 5)
        self.assertEqual(r.pushes, [])  # no opening claim for a form alone
        self.month = JUNE_BEDS()
        nuvolau.dense(r, minutes=3, rows=[])
        self.assertEqual(self.calls.count(nuvolau.HUT.booking_url), 8)
        self.assertEqual([p[0] for p in r.pushes], ["BEDS: Rifugio Nuvolau 24 Jun 2027"])
        self.assertEqual(self.step(), [])

    def test_timed_january_release_enables_minute_checks_immediately(self):
        self.assertIsNone(nuvolau.dense_until(T0))
        self.text = "Prenotazioni 2027 dal 10 gennaio alle ore 9:05"
        r = Recorder()
        with mock.patch.object(fast.tracker, "load_or_warn", return_value=[]):
            fast.run(r, scope="nuvolau", schedule="")
        self.assertEqual(self.calls.count(nuvolau.HUT.booking_url), 5)
        self.assertEqual(self.calls.count(PAGE), 1)
        self.assertEqual([p[0] for p in r.pushes], ["Nuvolau booking date · 2027-01-10 at 09:05"])
        end = T0 + dt.timedelta(minutes=25)
        self.assertEqual(nuvolau.dense_until(T0 - dt.timedelta(minutes=5)), end)
        self.assertIsNone(nuvolau.dense_until(T0 - dt.timedelta(minutes=6)))
        self.assertIsNone(nuvolau.dense_until(end))


class FastTicks(unittest.TestCase):
    def test_nuvolau_scope_skips_other_huts(self):
        with mock.patch.object(fast.beds, "run") as b, mock.patch.object(fast.nuvolau, "run") as n, \
                mock.patch.object(fast.tracker, "load_or_warn", lambda: []):
            fast.run(Recorder(), schedule="", scope="nuvolau")
            b.assert_not_called()
            n.assert_called_once()
            fast.run(Recorder(), schedule="", scope="all")
            b.assert_called_once()

    def test_test_alert_sends_one_push_per_type(self):
        r = Recorder()
        fast.send_tests(r)
        self.assertEqual(len(r.pushes), 2)
        self.assertEqual([p[1] for p in r.pushes], [5, 4])
        self.assertTrue(any("ANNOUNCEMENT" in p[0] for p in r.pushes))
        self.assertTrue(any("BEDS" in p[0] for p in r.pushes))


if __name__ == "__main__":
    unittest.main()


class WhenParsing(unittest.TestCase):
    def test_month_year_is_not_a_day(self):
        self.assertEqual(detect.when_mentions("Prenotazioni 2027: a partire da gennaio 2027 sul sito web"), [])
        self.assertEqual(detect.when_mentions("possible starting January 2027 on our website"), [])

    def test_real_dates(self):
        self.assertEqual(detect.when_mentions("dal 1 febbraio ore 9"), ["1 febbraio", "ore 9"])
