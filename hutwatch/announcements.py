"""One private record per actionable release. Never infer availability from website copy."""
from __future__ import annotations

import datetime as dt
import re
from dataclasses import dataclass

from . import detect, plan, state

# Restrict to booking language. Hut operating dates, meal offers and the ubiquitous
# "Book now" link are not evidence that the lodging system is accepting reservations.
_EXCLUDE = re.compile(
    r"restaurant|ristorante|dinner|cena\b|lunch|pranzo|tables?\b|tavol|deposit|payment|refund"
    r"|fully booked|sold out|al completo|esaurit|waitlist|waiting list|cancellat|annullat|scadenza"
    r"|check.?in|check.?out|non accettiamo|no longer|postponed indefinitely", re.I)
_RELEASE = re.compile(
    r"\b(?:open(?:ing|s)?|start(?:ing|s)?|from|begin(?:s|ning)?|available from|as of|"
    r"apert\w*|aprir\w*|iniz\w*|dal|dalle|a partire|il|data|scriveteci|ab|offnung)\b", re.I)
_NOW = re.compile(
    r"\b(?:bookings?|reservations?)\s+(?:for |summer |season |the |2027 |are |is |now )*(?:open|now available)\b"
    r"|\b(?:now accepting|now taking|we are accepting|we have opened)\s+(?:summer |2027 )*(?:bookings|reservations)"
    r"|\bprenotazioni\s+(?:per |la |il |stagione |estiva |2027 |sono |già |ora |finalmente )*(?:aperte|ora disponibili)\b"
    r"|\b(?:aperte|apriamo|abbiamo aperto) le prenotazioni\b", re.I)
_MONTHS = (
    "january|gennaio|januar|jänner|jan", "february|febbraio|februar|feb", "march|marzo|märz|mar",
    "april|aprile|apr", "may|maggio|mai", "june|giugno|juni|jun", "july|luglio|juli|jul",
    "august|agosto|aug", "september|settembre|sep", "october|ottobre|oktober|oct",
    "november|novembre|nov", "december|dicembre|dezember|dec")
_NUM = {m: i for i, group in enumerate(_MONTHS, 1) for m in group.split("|")}
_M = "(?:" + "|".join(_MONTHS) + ")"
_DAY = r"\d{1,2}(?:°|º|st|nd|rd|th)?"
_DATE = re.compile(rf"\b(?:(?P<day>{_DAY})\s+(?:di\s+)?(?P<month>{_M})|"
                   rf"(?P<mo>{_M})\s+(?P<d>{_DAY}))(?!\w)(?:,?\s+(?P<year>20\d\d))?"
                   r"|\b(?P<num>\d{1,2}[./]\d{1,2}[./](?:20)?\d\d)\b", re.I)
_TIME = re.compile(r"\b(?:(?:at|ore|alle|um)\s+)?(\d{1,2})(?::(\d\d)|\.(\d\d)(?![./]\d))?\s*(am|pm|uhr)?\b", re.I)


@dataclass(frozen=True)
class Notice:
    day: str
    time: str
    text: str


def _clock(tail: str) -> str:
    for m in _TIME.finditer(tail):
        h, minute, period = int(m[1]), int(m[2] or m[3] or 0), (m[4] or "").lower()
        if not (m[2] or m[3] or period or re.match("at|ore|alle|um", m[0], re.I)):
            continue
        if period in ("am", "pm"):
            if not 1 <= h <= 12:
                continue
            h = h % 12 + 12 * (period == "pm")
        if h < 24 and minute < 60:
            return f"{h:02d}:{minute:02d}"
    return ""


def _stay_range(text: str, night: dt.date) -> bool:
    """Reject explicit release stages which cannot include our target night."""
    month = rf"(?:{_MONTHS[night.month-1]})"
    sep = r"(?:-|–|—|to|through|al|bis)"
    pair = rf"(\d{{1,2}})(?:st|nd|rd|th)?\s*{sep}\s*(\d{{1,2}})(?:st|nd|rd|th)?"
    windows = (re.findall(rf"\b{month}\s+{pair}\b", text, re.I) +
               re.findall(rf"\b{pair}\s+{month}\b", text, re.I))
    return not windows or any(int(a) <= night.day <= int(b) for a, b in windows)


def _month(m: re.Match) -> int:
    if m["num"]:
        return int(re.split(r"[./]", m["num"])[1])
    return _NUM[(m["month"] or m["mo"]).casefold()]


def _open_now(text: str, night: dt.date) -> bool:
    if not detect.YEAR_2027.search(text) or detect.NEGATIVE.search(text):
        return False
    # A named stay month is useful ("bookings for June are open"). A named
    # release month ("bookings open in January") is not an opening today.
    if re.search(r"\b(?:will|soon|later|tomorrow|next|coming|starting|from|dal|dalle|in seguito|domani"
                 r"|prossimamente|2026|closed|chiuse|not|non|if|when|quando|until|expected|planned"
                 r"|previst\w*|possible|possibile|saranno|ancora|a partire)\b", text, re.I) or "?" in text or _clock(text):
        return False
    month = rf"(?:{_MONTHS[night.month-1]})"
    days = rf"{_DAY}(?:\s*(?:-|–|—|to|through|al|bis)\s*{_DAY})?"
    stay = re.search(rf"\b(?:for|per)\s+(?:il mese di |the month of |il |stays? )?"
                     rf"(?:{days}\s+{month}|{month}(?:\s+{days})?)\b", text, re.I)
    if stay:
        bounds = [int(x) for x in re.findall(r"\d+", stay[0])]
        if bounds and not bounds[0] <= night.day <= bounds[-1]:
            return False
        text = text[:stay.start()] + text[stay.end():]
    if _DATE.search(text) or re.search(rf"\b{_M}\b", text, re.I):
        return False
    return bool(_NOW.search(re.sub(r"[\s:–—,-]+", " ", text)))


def notices(sentences: list[str], night: dt.date, *, allow_open: bool) -> list[Notice]:
    """Parse release dates and explicit statements that 2027 bookings are open."""
    today = state.today_rome()
    out = []
    for i, text in enumerate(sentences):
        if not detect.BOOKING_TERMS.search(text) or _EXCLUDE.search(text):
            continue
        if not _DATE.search(text) and i + 1 < len(sentences):
            nxt = sentences[i + 1]
            if (not detect.BOOKING_TERMS.search(nxt) and not _EXCLUDE.search(nxt)
                    and re.match(r"^(?:data\b|date\b|from\b|dal\b|opening\b|apertura\b)", nxt, re.I)
                    and _DATE.search(nxt)):
                text = text + " " + nxt
        # Some huts release June, July and August separately. A release only
        # for another stay month is irrelevant even if its sale date is in January.
        stay_months = {_NUM[m.casefold()] for m in re.findall(rf"\b({_M})\b", text, re.I)
                       if 6 <= _NUM[m.casefold()] <= 9}
        if (stay_months and night.month not in stay_months) or not _stay_range(text, night):
            continue
        if re.search(r"\b(?:not open on|will not open|cancelled|annullat\w*)\b", text, re.I):
            continue
        if re.search(r"\b20(?:2[0-5]|2[89]|[3-9]\d)\b", text):
            continue
        if allow_open and _open_now(text, night):
            out.append(Notice("open", "", text))
            continue
        # "20–30 June: bookings open 1 February" lists the stay first.
        dates = list(_DATE.finditer(text))
        m = next((d for d in dates if _month(d) != night.month), dates[0] if dates else None)
        if m:
            prefix = text[:m.start()]
            if re.search(r"\b(?:not (?:yet )?(?:open|available)|closed|chius\w*)\s+(?:from|until|dal|on)\s*$",
                         prefix, re.I):
                continue
            if _month(m) == night.month and (detect.NEGATIVE.search(prefix) or
                    not re.search(r"(?:bookings?|reservations?|prenotazioni).{0,35}"
                                  r"(?:\bopens?|\bstart\w*|\baprir\w*|\bapert\w*)\s*(?:on|il|dal)?\s*$",
                                  prefix, re.I)):
                continue
            if not _RELEASE.search(prefix) or re.search(r"(?:closed|chius\w*|until|fino al|deadline)\s*$", prefix, re.I):
                continue
            if detect.NEGATIVE.search(prefix) and not re.search(
                    r"(?:open(?:s|ing)|apert\w+|aprir\w+|start\w+|data|from|dal)\b", prefix, re.I):
                continue
            try:
                if m["num"]:
                    d, mo, y = map(int, re.split(r"[./]", m["num"]))
                    year = y if y > 99 else 2000 + y
                else:
                    mo = _NUM[(m["month"] or m["mo"]).casefold()]
                    d = int(re.match(r"\d+", m["day"] or m["d"])[0])
                    year = int(m["year"] or (night.year - (mo > night.month)))
                release = dt.date(year, mo, d)
            except ValueError:
                continue
            if mo == night.month and re.search(
                    r"\b(?:stays?|nights?|soggiorn\w*|pernottament\w*|arrival|arrivo)\b", prefix, re.I):
                continue
            if not today <= release <= night:
                continue
            if re.search(r"\b2026\b", text) and not (release.year == 2026 and detect.YEAR_2027.search(text)):
                continue
            out.append(Notice(release.isoformat(), _clock(text[m.end():]), text))
    return out


def send(st: dict, notifier, name: str, night: dt.date, candidates: list[tuple[Notice, str]],
         *, extra_actions=None, suppress=False, open_title=None) -> None:
    """Coalesce translations, enrich a date when its time appears and retry failed pushes."""
    if not plan.announcements:
        return
    seen = st.setdefault("notices", {})
    by_day = {}
    for notice, url in candidates:
        if notice.day not in by_day or (notice.time and not by_day[notice.day][0].time):
            by_day[notice.day] = (notice, url)
    for day, (notice, url) in by_day.items():
        key = f"{night}/{name}/{day}"
        if key in seen and (not notice.time or seen[key]["time"] == notice.time):
            continue
        if day == "open":
            title = open_title or f"{name} is accepting booking requests"
        else:
            title = f"{name} booking date · {day}" + (f" at {notice.time}" if notice.time else "")
        message = f"For {night:%d %b %Y}, 2 guests. Availability unverified.\n{notice.text[:400]}"
        if not suppress:
            ok = notifier.ntfy(title, message, priority=4, click=url, tags=["calendar"],
                               extra_actions=extra_actions if day == "open" else None)
            if not ok and notifier.ntfy_topic:
                continue
            if not notifier.ntfy_topic:
                notifier.telegram(f"{title}\n{message}\n{url}")
        seen[key] = {"time": notice.time, "at": state.iso(state.now()), "source": url,
                     "sent": not suppress}
