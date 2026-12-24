# How each hut is checked

All checks use the honest User-Agent in `hutwatch/http.py`, read-only requests (no carts,
holds, enquiry forms, personal data or payments) and nothing that gets around bot
protection. Results are never published: the public [STATUS.md](STATUS.md) shows only
whether each check ran and worked.

[Timing and private target selection](README.md) apply to all the candidates below.
Only selected dates and huts are checked. Operational errors stay in the monitor history.

## Night of 22 June 2027 (check-in Tue 22, check-out Wed 23)

| Hut | Runs on | How |
|---|---|---|
| Rifugio Fanes | Mac, hourly | `fanes_family`: Booking Südtirol widget API, `GET api.widgets.bookingsuedtirol.com/v6/properties/13308/availabilities`, per-arrival-night rules, asked as one room for 2 and as two 1-person units (dorm beds). A single free night between bookings under a 2-night minimum is invisible to this API, so phoning can still find beds. |
| Rifugio Lavarella | Mac, hourly | `fanes_family`, property 13004 |
| Berggasthaus Pederü | Mac, hourly | `fanes_family`, property 10716 |
| Rifugio Fodara Vedla | Mac, hourly | `fanes_family`, property 12869 |
| Rifugio Sennes | page watch, 4 h | No booking engine (reCAPTCHA enquiry form, deposit links): change detection on sennes.com home + contact page. |
| Rifugio Biella | GitHub, 15 min | `planyo`: Planyo resource search (site 67368, `quantity=2`) plus the calendar's `fetch-data.php` feed to tell full / closed / not yet on sale. Booking window is 365 days ahead. |
| Ücia dles Muntagnoles | page watch, 4 h | Contact form / email only: change detection on the info & reservations page. |

The Booking Südtirol API answers HTTP 403 to GitHub's hosted runners (cloud IP ranges)
while serving the same honest request from an ordinary connection. That is bot
protection, so those four huts are not queried from GitHub (`blocked_on_ci`) and run from
the Mac via launchd (`scripts/install_launchd.sh`), only while it is awake and online.

## Night of 23 June 2027 (check-in Wed 23, check-out Thu 24)

| Hut | Runs on | How |
|---|---|---|
| Rifugio Lagazuoi | GitHub, 15 min | `disponibilita_php`: one `GET disponibilita.php?prm=..&chm=..` (month calendar with per-night, per-room-type bed counts). Sold out and closed look the same. Also works for Rifugio Tissi. |
| Rifugio Scotoni | GitHub, 15 min | `bukly`: `GET scotoni.bukly.com/booking?rooms=2&checkin=..&checkout=..` (JSON embedded in the page); beds counted by the checker. |
| Rifugio Col Gallina | GitHub, 15 min | `bukly`, slug `rifugiocolgallina` |
| Capanna Alpina | page watch, 4 h | No website of its own found (listed as a restaurant; beds unconfirmed): change detection on the Alta Badia tourism listing. |
| Rifugio Averau | GitHub, 15 min | `bukly`, slug `rifugioaverau` |
| Rifugio Scoiattoli | GitHub, 15 min | `scoiattoli_booking`: the site's own step-1 search, `GET rifugioscoiattoli.it/booking/?action=invia&arrivo_insert=..&partenza_insert=..&nadulti=2` (shows availability, books nothing). |
| Rifugio Cinque Torri | page watch, 4 h | Email/phone booking only: change detection on the rooms page + home. |
| Rifugio Nuvolau | GitHub | See below; also checked for 24 Jun. |

## Rifugio Nuvolau · candidate nights of 24 and 23 June 2027

Look for the VikBooking search action and both date inputs in the same form.
Try the Italian form if the English view is unreadable. The June calendar must
return the expected room IDs, internally consistent capacities and the requested
night. Count beds across dorms. A **BEDS** alert requires an enabled search and
at least two beds. A disabled form blocks inventory alerts even if calendar cells
show free beds. A maintenance notice alone leaves availability unknown.

Check the Italian and English homepages, booking information and fetched forms
for specific release dates and explicit 2027 opening announcements. Combine
translations. The **Check Nuvolau** prompt covers an opening announcement or
a strong signal from only one working view (newly active search or two beds
on the requested night). Keep a separate delivery record for the bed alert.
No prompt follows a confirmed bed alert or a current count below two.

## Night of 28 June 2027

Check the CAI listing and official site of each selected hut. Only an explicit
booking release date or confirmation that 2027 reservations are being accepted
can alert. A widget, seasonal opening or generic booking link is insufficient.
An announcement cannot confirm availability. The optional email button opens
a draft on the recipient's device.

## Inventory and health

The monitor requires two places. Split-room offers are labelled. A result available
only for a longer stay is classified as a stay restriction. Check failures, times and
last results remain in the private repository. The public snapshot reports only
aggregate monitor health when a private selection is active.
