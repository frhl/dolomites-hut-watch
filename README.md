# Dolomites hut watch

A read-only monitor for two guests on Alta Via 1 in June 2027. It never submits
enquiries, holds beds, makes reservations or pays. See [check methods](CHECKERS.md)
and the [public health snapshot](STATUS.md).

## What reaches the phone

- **BEDS** means the engine reported room for two on the selected night. The push
  includes both dates and a link to verify the offer. Beds in different rooms are
  marked SPLIT. A Nuvolau calendar count cannot prove that checkout will accept the
  stay. The form must also be enabled.
- A **booking date** gives a specific release day published by a hut. It includes
  the source text and does not promise beds. For huts handled manually, an explicit
  statement that 2027 reservations are open can also trigger a message.
- **Check Nuvolau** asks you to verify the night manually. It can appear if the hut
  announces that 2027 bookings are open, a newly enabled form has an unreadable
  calendar, or the calendar shows space for two but the form cannot be verified.
  The first prompt covers all three signals for the night. A later **BEDS** alert
  remains independent. A readable result below two beds stays quiet.
- A continuing offer sends one push. A new offer after a known unavailable result
  can alert again. Network failures and maintenance leave availability unknown and
  preserve the last successful result for comparison. An unsuccessful push is retried
  on the next check if the offer remains available.
- Cosmetic changes, generic calendar widgets, operating seasons, routine outages,
  recoveries and withdrawn offers stay off the phone. Inspect health separately.

## Choosing targets

The sibling private repo is checked out at `private/` and is ignored by Git.
Production commands require `private/watch.json`. Its `targets` object maps ISO
check-in dates to lists of hut IDs from the checker configuration. A date and hut
must match a configured pair. Set `announcements` to true for release dates and
manual checks and booking openings, or false for inventory alerts only.

The private `AV1-booking-tracker.xlsx` supplies contact numbers and a second stop
rule. A row marked Booked in its Nights tab stops the entire night. Use Holding
for a fallback if you still want to hear about a preferred hut. The online
itinerary is not synchronised automatically. Change the private allow-list when
your plans change. Past nights stop automatically using Europe/Rome dates.

## Timing

- The Mac trigger uses the signed-in GitHub CLI to start the existing public
  workflows. Run `python3 scripts/mac_dispatch.py --install` once from a stable
  Python installation. Use `--dry-run` to preview or `--uninstall` to remove.
  It runs when logged in, awake and online. It uses no copied token. Launch logs
  are in `~/Library/Logs/dolomites-dispatch.log`.
- GitHub's own schedules run independently and may arrive late. Both paths use
  the same concurrency group per workflow, the same private state and a check for
  recent runs. A missed slot is never replayed in a burst.
- Inventory checks target 15 minutes. Nuvolau targets 5 minutes from 15 December
  2026 through 15 February 2027 UTC. From 31 January 21:00 through 3 February
  00:00 UTC, the same job also checks inventory at roughly one-minute intervals
  for up to five minutes per run. If it detects an exact release time, it also
  uses this cadence from ten minutes before to twenty minutes after the release
  (Europe/Rome). These probes share the normal bed history and require a running job.
- The page check targets four hours and refreshes the public health snapshot.
  Check the generation time. OVERDUE means two target intervals have elapsed at
  snapshot time. Inspect the private repository for current per-hut results.
- The separate hourly Mac job handles Booking Südtirol only when selected.
  The optional cron-job.org integration is independent of the Mac trigger.
  Keep just one external trigger active.

## Privacy and verification

Actions checks out the private state repo using `STATE_DEPLOY_KEY`. Pushes use
`NTFY_TOPIC`. Keep that topic private. Public workflows disable issue posting.
The [private status table](https://github.com/frhl/dolomites-hut-watch-state/tree/main/state)
is refreshed by the inventory workflow. Live results, last successful status, announcements and counters are in
`private/state/{beds,nuvolau,pages}.json`. Delivery errors and exceptions are
recorded in `private/state/last_errors.json`. A successful workflow alone cannot
confirm that a booking site was readable.

Use Python 3.12 with `pip install -r requirements.txt`. Run the offline suite with
`python -m unittest discover`. For read-only live checks use `python -m hutwatch fast
--dry-run` or `python -m hutwatch pages --dry-run`. These use temporary state
and never deliver notifications. Manual test pushes require an explicit test flag.
