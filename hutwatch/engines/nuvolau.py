"""Engine for Rifugio Nuvolau (rifugionuvolau.it): VikBooking (WordPress plugin, v1.8.15).

Observed 2026-11-08 (see tests/fixtures/nuvolau/README.md):

- "book now" on /en/booking/ leads to /en/booking-form/, a page holding the VikBooking
  search view inside <div class="wrap plugin-container">. In the plugin source
  (site/views/vikbooking/tmpl/default.php, tag 1.8.15) that view prints only
  VikBooking::getDisabledBookingMsg() when the global "allow bookings" switch is off,
  else <div class="vbdivsearch vbo-search-mainview"><form ...task=search...>.
  Today the container holds just "Rooms closed, see you in June 2027!".
  -> FORM STATE = the master on/off switch for selling beds.
- The engine's own calendar is the VikBooking "availability" view (/en/availability/).
  Its month <select> submits month=<UTC-midnight unix ts of day 1>; the same parameter
  works as a plain GET (verified: month=1811808000 rendered June 2027), so we GET:
      /en/availability/?view=availability&room_ids[0]=4&...&room_ids[4]=7&showtype=2&month=TS
  It takes no guest count and no stay length: one row per room type, one cell per
  NIGHT (template counts bookings with checkin <= day < checkout):
      <td class="vbo-occupied-cell[ vbo-partially-cell]" data-cell-date="24/06/2027" ...>
        <span class="vbo-availability-day-container" data-units-booked="B"
              data-units-left="L">L</span></td>
      <td class="vbo-free-cell" data-cell-date=".." data-cell-ts=".."></td>   (no span)
  Each "room" is a bed type ("Bed in a shared N-bed room") whose units are beds:
  3+4+4+5+8 = 24, the hut's stated 24 beds. Free beds for a night = sum over room
  types; the `guests` threshold is applied here. Closed season and sold out look the
  same (all units booked: closures are stored as bookings), hence the form check.

Status mapping (check):
  form disabled                        -> CLOSED  (1 request; calendar not fetched)
  form live, free beds >= guests       -> AVAILABLE
  form live, free beds <  guests       -> FULL    (incl. dates not yet released)
  unrecognised cell class on the night -> UNKNOWN
MIN_STAY never: the calendar shows no stay rules (VikBooking restrictions may still
refuse a 1-night stay at checkout; not observable while bookings are disabled).

hut.params (all optional; defaults below are Nuvolau's observed values):
    form_url          VikBooking search-view page (disabled message lives here)
    availability_url  VikBooking availability-view page
    room_ids          room-type ids, in the order the page's own form sends them
    room_units        {room_id: beds}, used only for a fully free cell (no span)
    probe_month       "YYYY-MM" month that booking_open() scans for free beds
    date_order        "dmy" | "mdy" | "ymd", order of data-cell-date
"""

from __future__ import annotations

import calendar
import datetime as dt
import html
import re
from dataclasses import dataclass, field
from html.parser import HTMLParser
from typing import Any

from hutwatch.engines.base import CheckResult, Hut, Status
from hutwatch.extract import SKIP_TAGS, extract
from hutwatch.http import Fetch, FetchError

DEFAULTS: dict[str, Any] = {
    "form_url": "https://rifugionuvolau.it/en/booking-form/",
    "availability_url": "https://rifugionuvolau.it/en/availability/",
    "room_ids": [4, 6, 8, 5, 7],
    "room_units": {"4": 3, "6": 4, "8": 4, "5": 5, "7": 8},
    "probe_month": "2027-06",
    "date_order": "dmy",
}

_CONTAINER_RE = re.compile(r'<div\s+class="wrap\s+plugin-container"\s*>', re.I)
_ROOM_SPLIT_RE = re.compile(r"""<div\b[^>]*\sclass=["'][^"']*\bvbo-availability-room-container\b[^"']*["'][^>]*>""", re.I)
_H4_RE = re.compile(r"<h4>(.*?)</h4>", re.S | re.I)
_TABLE_RE = re.compile(r"""<table\b[^>]*\sid=["']vbo-av-table-(\d+)["'][^>]*>(.*?)</table>""", re.S | re.I)


def _clean(fragment: str) -> str:
    text = re.sub(r"<[^>]+>", " ", fragment)
    return re.sub(r"\s+", " ", html.unescape(text)).strip()


def _params(hut: Hut) -> dict[str, Any]:
    return {**DEFAULTS, **(hut.params or {})}


def _check_maintenance(text: str) -> None:
    # The hut can return HTTP 200 with a bilingual maintenance page in place of
    # either view. Only use visible text, and keep unfamiliar pages as errors.
    visible = extract(text).text.casefold()
    if ("come back in a few minutes, i am working to improve this system" in visible or
            "torna a visitarci tra qualche minuto, sto lavorando per migliorare il sistema" in visible):
        raise FetchError("Nuvolau booking site under maintenance. Availability unknown.")


# --- booking form (master switch) ---------------------------------------------------

@dataclass
class FormState:
    enabled: bool
    message: str = ""  # the disabled-booking message, when disabled


class _Search(HTMLParser):
    """Look for the three VikBooking controls in one usable form, independent of CSS."""
    def __init__(self):
        super().__init__()
        self.blocked = []
        self.fields = None
        self.enabled = False

    def handle_starttag(self, tag, attrs):
        a = dict(attrs)
        if tag in {"area", "base", "br", "col", "embed", "hr", "img", "link", "meta", "source", "track", "wbr"}:
            return
        hidden = ("hidden" in a or a.get("aria-hidden") == "true"
                  or re.search(r"(?:display\s*:\s*none|visibility\s*:\s*hidden)", a.get("style") or "", re.I))
        if tag != "input" and (tag in SKIP_TAGS or tag in self.blocked or hidden or "disabled" in a):
            self.blocked.append(tag)
        if self.blocked:
            return
        if tag == "form":
            self.fields = set()
        if tag == "input" and self.fields is not None and "disabled" not in a:
            name = a.get("name")
            if name == "task" and a.get("value") == "search":
                self.fields.add(name)
            if name in ("checkindate", "checkoutdate") and (a.get("type") or "").lower() != "hidden" and not hidden:
                self.fields.add(name)

    def handle_endtag(self, tag):
        if self.blocked:
            if self.blocked[-1] == tag:
                self.blocked.pop()
        elif tag == "form":
            if self.fields == {"task", "checkindate", "checkoutdate"}:
                self.enabled = True
            self.fields = None


def parse_form(text: str) -> FormState:
    """VikBooking search-view page -> enabled / disabled(message). FetchError otherwise."""
    _check_maintenance(text)
    m = _CONTAINER_RE.search(text)
    if m:
        # A plain disabled message in the main view outweighs a sidebar widget.
        inner = text[m.end():].split("</div>", 1)[0]
        if not re.search(r"<(form|input|select|script|div)\b", inner, re.I):
            msg = _clean(inner)
            if re.search(r"\b(closed|disabled|unavailable|chius\w*|not (?:yet )?(?:open|available))\b", msg, re.I):
                return FormState(False, msg)
    search = _Search()
    search.feed(text)
    search.close()
    if search.enabled:
        return FormState(True)
    raise FetchError("nuvolau: no complete booking search form or disabled message")


# --- availability calendar ----------------------------------------------------------

@dataclass
class Cell:
    classes: list[str]
    booked: int | None   # None: no span (fully free cell)
    left: int | None


@dataclass
class Room:
    id: int
    name: str
    cells: dict[dt.date, Cell] = field(default_factory=dict)
    units: int | None = None  # beds of this type (from spans, else params)

    def free(self, night: dt.date) -> int | None:
        """Free beds that night; None if the cell is not understood."""
        c = self.cells[night]
        if c.left is not None:
            if "vbo-occupied-cell" not in c.classes or c.left < 0:
                return None
            if (c.left > 0) != ("vbo-partially-cell" in c.classes):
                return None
            return c.left
        if "vbo-partially-cell" in c.classes:
            return None  # missing counts
        if "vbo-free-cell" in c.classes and "vbo-occupied-cell" in c.classes:
            return None
        if "vbo-free-cell" in c.classes:
            return self.units
        if "vbo-occupied-cell" in c.classes:
            return 0
        return None


@dataclass
class Month:
    year: int
    month: int
    rooms: list[Room]

    @property
    def label(self) -> str:
        return dt.date(self.year, self.month, 1).strftime("%B %Y")

    @property
    def total_units(self) -> int | None:
        u = [r.units for r in self.rooms]
        return None if any(x is None for x in u) else sum(u)  # type: ignore[arg-type]

    def nights(self) -> list[dt.date]:
        return sorted({d for r in self.rooms for d in r.cells})

    def free_by_room(self, night: dt.date) -> list[tuple[Room, int | None]]:
        if any(night not in r.cells for r in self.rooms):
            raise FetchError(f"nuvolau: {night} missing from the {self.label} calendar")
        return [(r, r.free(night)) for r in self.rooms]

    def free_total(self, night: dt.date) -> int | None:
        vals = [f for _, f in self.free_by_room(night)]
        return None if any(v is None for v in vals) else sum(vals)  # type: ignore[arg-type]


def _parse_date(s: str, order: str) -> dt.date:
    parts = re.split(r"[/.\-]", s.strip())
    if len(parts) != 3 or not all(p.isdigit() for p in parts):
        raise FetchError(f"nuvolau: unparseable data-cell-date {s!r}")
    a, b, c = (int(p) for p in parts)
    try:
        if order == "ymd" or len(parts[0]) == 4:
            return dt.date(a, b, c)
        if order == "mdy":
            return dt.date(c, a, b)
        return dt.date(c, b, a)
    except ValueError as e:
        raise FetchError(f"nuvolau: bad data-cell-date {s!r}: {e}") from e


class _Days(HTMLParser):
    """Read calendar attributes by name. Incomplete counts must never become zero."""
    def __init__(self, room: Room, order: str):
        super().__init__()
        self.room, self.order = room, order
        self.cell = None

    def handle_starttag(self, tag, attrs):
        a = dict(attrs)
        if tag == "td":
            self.cell = None
            if "data-cell-date" not in a:
                return
            day = _parse_date(a["data-cell-date"] or "", self.order)
            if day in self.room.cells:
                raise FetchError("nuvolau: duplicate night in a room")
            self.cell = Cell((a.get("class") or "").split(), None, None)
            self.room.cells[day] = self.cell
        if self.cell and ("data-units-left" in a or "data-units-booked" in a):
            booked, left = a.get("data-units-booked"), a.get("data-units-left")
            if (self.cell.left is not None or not (booked or "").isdigit()
                    or not re.fullmatch(r"-?\d+", left or "")):
                raise FetchError("nuvolau: incomplete or conflicting calendar counts")
            self.cell.booked, self.cell.left = int(booked), int(left)

    def handle_endtag(self, tag):
        if tag == "td":
            self.cell = None


def parse_month(text: str, room_units: dict | None = None, date_order: str = "dmy") -> Month:
    """Availability view -> Month. Raises FetchError if the page isn't recognisable."""
    room_units = {str(k): int(v) for k, v in (room_units or {}).items()}
    rooms: list[Room] = []
    for chunk in _ROOM_SPLIT_RE.split(text)[1:]:
        tm = _TABLE_RE.search(chunk)
        if not tm:
            continue
        hm = _H4_RE.search(chunk[: tm.start()])
        room = Room(id=int(tm.group(1)), name=_clean(hm.group(1)) if hm else f"room {tm.group(1)}")
        days = _Days(room, date_order)
        days.feed(tm.group(2))
        days.close()
        seen_units = [c.booked + c.left for c in room.cells.values() if c.left is not None]
        if not room.cells:
            raise FetchError(f"nuvolau: availability table for room {room.id} has no day cells")
        expected = room_units.get(str(room.id))
        if len(set(seen_units)) > 1 or (expected and seen_units and expected != seen_units[0]):
            raise FetchError("nuvolau: inconsistent room capacity")
        room.units = seen_units[0] if seen_units else expected
        rooms.append(room)
    if not rooms:
        _check_maintenance(text)
        raise FetchError("nuvolau: no VikBooking availability tables in response")
    months = {(d.year, d.month) for r in rooms for d in r.cells}
    if len(months) != 1:
        raise FetchError(f"nuvolau: availability cells span several months: {sorted(months)}")
    (year, month), = months
    return Month(year, month, rooms)


def month_ts(year: int, month: int) -> int:
    """Value the page's own month <select> sends: unix ts of day 1, 00:00 UTC."""
    return calendar.timegm((year, month, 1, 0, 0, 0))


def availability_params(room_ids: list, year: int, month: int) -> dict[str, Any]:
    """Same query the page's own month form uses (room_ids[i] indexed, showtype=2)."""
    p: dict[str, Any] = {"view": "availability"}
    for i, rid in enumerate(room_ids):
        p[f"room_ids[{i}]"] = int(rid)
    p["showtype"] = 2
    p["month"] = month_ts(year, month)
    return p


def _get(fetch: Fetch, url: str, **kw):
    resp = fetch("GET", url, **kw)
    if resp.status >= 400:
        raise FetchError(f"HTTP {resp.status} from {resp.url}")
    return resp


def fetch_form(fetch: Fetch, p: dict[str, Any]) -> FormState:
    return parse_form(_get(fetch, p["form_url"]).text())


def fetch_month(fetch: Fetch, p: dict[str, Any], year: int, month: int) -> Month:
    resp = _get(fetch, p["availability_url"], params=availability_params(p["room_ids"], year, month))
    mo = parse_month(resp.text(), p.get("room_units"), p.get("date_order", "dmy"))
    if sorted(r.id for r in mo.rooms) != sorted(p["room_ids"]):
        raise FetchError("nuvolau: missing, duplicate or unrecognised room")
    if (mo.year, mo.month) != (year, month):
        raise FetchError(f"nuvolau: asked for {year}-{month:02d}, calendar shows {mo.label}")
    return mo


# --- public API ---------------------------------------------------------------------

def _room_line(room: Room, free: int, dup: bool) -> str:
    name = f"{room.name} #{room.id}" if dup else room.name  # two rooms are "4-bed"
    return f"{name}: {free} free" + (f" of {room.units}" if room.units is not None else "")


def classify(month: Month, night: dt.date, guests: int) -> CheckResult:
    pairs = month.free_by_room(night)
    bad = [r for r, f in pairs if f is None]
    if bad:
        cls = " ".join(bad[0].cells[night].classes)
        return CheckResult(Status.UNKNOWN, f"unrecognised calendar cell class={cls!r} on {night}")
    names = [r.name for r in month.rooms]
    free = [(r, f) for r, f in pairs if f]  # type: ignore[misc]
    total = sum(f for _, f in free)
    options = [_room_line(r, f, names.count(r.name) > 1) for r, f in free]
    units = month.total_units
    of = f"/{units}" if units is not None else ""
    if total >= guests:
        return CheckResult(Status.AVAILABLE, f"{total}{of} beds free: " + "; ".join(options), options,
                           split=max(f for _, f in free) < guests)
    if total == 0:
        return CheckResult(Status.FULL, f"no bed free (0{of}; sold out, or night not released yet)")
    return CheckResult(Status.FULL, f"only {total}{of} bed(s) free, need {guests}: "
                       + "; ".join(options), options)


def check(hut: Hut, night: dt.date, guests: int, fetch: Fetch) -> CheckResult:
    p = _params(hut)
    form = fetch_form(fetch, p)
    if not form.enabled:
        return CheckResult(Status.CLOSED, f"bookings disabled on site: {form.message!r}")
    return classify(fetch_month(fetch, p, night.year, night.month), night, guests)


def booking_open(hut: Hut, fetch: Fetch) -> tuple[bool, str]:
    """True once VikBooking's booking switch is on (search form replaces the disabled
    message), even if every night is already taken. 2 requests: form + probe month."""
    p = _params(hut)
    year, month = (int(x) for x in str(p["probe_month"]).split("-"))
    form = fetch_form(fetch, p)
    try:
        mo = fetch_month(fetch, p, year, month)
    except FetchError as e:
        if form.enabled:  # opening-day overload must not hide the one signal that matters
            return True, f"booking form is live; {year}-{month:02d} calendar fetch failed: {e}"
        raise
    free = [(d, n) for d in mo.nights() if (n := mo.free_total(d))]
    first = ""
    if free:
        day, count = free[0]
        first = f"{day.isoformat()} ({count} {'bed' if count == 1 else 'beds'})"
    if form.enabled:
        if free:
            return True, (f"booking form is live; first {year} date showing beds: {first}; "
                          f"{len(free)} night(s) with free beds in {mo.label}")
        return True, (f"booking form is live, but no free bed on any night of {mo.label} "
                      "(sold out, or those dates not released yet)")
    if free:
        return False, (f"Bookings still disabled ({form.message!r}). The {mo.label} "
                       f"calendar shows free beds from {first}.")
    return False, (f"bookings disabled: {form.message!r}; {mo.label} calendar fully blocked "
                   f"({len(mo.nights())} nights, 0 free beds)")
