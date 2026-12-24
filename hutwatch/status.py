"""Public STATUS.md: last-run times and OK / FAILING per check. Nothing else.

Built from the private state, but only from fields that do not depend on availability
(run times and consecutive-failure counters), so the file - and the keep-alive commit
that page-watch makes with it - is identical whether huts are full or have beds.
"""

from __future__ import annotations

import datetime as dt

from . import beds, beds_config, fast, nuvolau, pagewatch, pagewatch_config, plan, state

OUT = state.ROOT / "STATUS.md"


def _t(s: str | None) -> str:
    if not s:
        return "never"
    return state.parse(s).astimezone(dt.timezone.utc).strftime("%Y-%m-%d %H:%M")


def _health(rec: dict | None) -> str:
    if not rec:
        return "not checked yet"
    n = rec.get("consecutive_failures", 0)
    return "OK" if n == 0 else f"FAILING ({n} run{'s' if n > 1 else ''} in a row)"


def _nuvolau_run(now: dt.datetime, last: str | None) -> str:
    # Match the external scheduler's UTC window. Allow one late tick.
    utc = now.astimezone(dt.timezone.utc)
    interval = 5 if fast.peak(utc.date()) else 15
    stamp = _t(last)
    if last and utc - state.parse(last) >= dt.timedelta(minutes=2 * interval):
        stamp += " (OVERDUE)"
    return f"| Nuvolau watch (target every {interval} min) | {stamp} |"


def render(now: dt.datetime | None = None) -> str:
    now = now or state.now()
    pages = state.load(pagewatch.STATE_FILE)
    bst = state.load(beds.STATE_FILE)
    nst = state.load(nuvolau.STATE_FILE)
    rows = []
    for n in beds_config.NIGHTS:
        for bh in n.huts:
            if not plan.wants(n.night, bh.hut.id):
                continue
            if bh.hut.params.get("blocked_on_ci"):
                rows.append((n.night, bh.hut.name, "Mac (hourly)", "not published"))
            else:
                rows.append((n.night, bh.hut.name, "cancellation-watch",
                             _health(bst.get("entries", {}).get(f"{n.night}/{bh.hut.id}"))))
    for n in nuvolau.NIGHTS:
        if not plan.wants(n.night, nuvolau.HUT.id):
            continue
        rows.append((n.night, nuvolau.HUT.name, "cancellation-watch",
                     _health(nst.get("entries", {}).get(f"{n.night}/{nuvolau.HUT.id}"))))
    if any(plan.wants(n.night, nuvolau.HUT.id) for n in nuvolau.NIGHTS):
        rows.append((None, f"{nuvolau.HUT.name} booking form", "cancellation-watch",
                 _health(nst.get("opening"))))
        for url in nuvolau.ANNOUNCE_PAGES:
            rows.append((None, f"{nuvolau.HUT.name} page {url}", "cancellation-watch",
                     _health(nst.get("pages", {}).get(url))))
    for p in pagewatch_config.PAGES:
        h = pagewatch_config.hut(p.hut)
        if not plan.wants(h.night, h.id):
            continue
        rows.append((h.night, f"{h.name}: {p.label}", "page-watch", _health(pages.get("pages", {}).get(p.id))))

    if plan.configured():
        # One health indicator per workflow instead of disclosing the private allow-list.
        groups = {}
        for _, _, runner, health in rows:
            groups.setdefault(runner, []).append(health)
        rows = []
        for runner, checks in groups.items():
            label = ("some checks failing" if any(h.startswith("FAIL") for h in checks) else
                     "OK" if all(h == "OK" for h in checks) else "partial coverage")
            rows.append((None, "Selected checks", runner, label))
    lines = [
        "# Status",
        "",
        "Health snapshot from the last page check. Check the generation time first. Results, availability",
        "and page text stay in a private repository. This page shows when the checks",
        "ran and whether they worked. See [CHECKERS.md](CHECKERS.md).",
        "",
        f"Generated: {now.astimezone(dt.timezone.utc):%Y-%m-%d %H:%M} UTC",
        "",
        "| Watch | Last run (UTC) |",
        "|---|---|",
        f"| page-watch (every 4 h) | {_t((pages.get('last_run') or {}).get('at'))} |",
        f"| cancellation-watch (every 15 min) | {_t(bst.get('last_run'))} |",
        _nuvolau_run(now, nst.get("last_run")),
        "",
        "| Night | Check | Run by | Status |",
        "|---|---|---|---|",
    ]
    for night, what, by, health in rows:
        lines.append(f"| {night.strftime('%d %b %Y') if night else '-'} | {what} | {by} | {health} |")
    return "\n".join(lines) + "\n"


def write() -> None:
    text = render()
    if not OUT.exists() or OUT.read_text() != text:
        OUT.write_text(text)


def write_private_inventory() -> None:
    """A readable status alongside the private state files. Never copy page text or error bodies."""
    rows = []
    results = {
        "available": "**Space for two reported** · verify on site",
        "closed": "Bookings disabled or night not offered",
        "full": "No offer for two",
        "min_stay": "One-night stay restricted",
        "unknown": "Unknown · check failed",
    }
    for path, nights in ((beds.STATE_FILE, beds_config.NIGHTS), (nuvolau.STATE_FILE, nuvolau.NIGHTS)):
        st = state.load(path)
        for night in nights:
            for bh in night.huts:
                hut = bh.hut
                if not plan.wants(night.night, hut.id):
                    continue
                rec = st.get("entries", {}).get(f"{night.night}/{hut.id}")
                if not rec:
                    continue
                error = rec.get("last_error") or ""
                condition = results.get(rec.get("status"), "Unknown")
                if error or rec.get("consecutive_failures"):
                    condition = "Unknown · " + ("site maintenance" if "under maintenance" in error
                                                else "check failed")
                elif rec.get("alert_pending"):
                    condition += " · push pending"
                rows.append(f"| {night.night} | [{hut.name}]({hut.booking_url}) | {condition} | "
                            f"{_t(st.get('last_run'))} | {_t(rec.get('last_alert'))} |")
    manual = state.load(pagewatch.STATE_FILE)
    for hut in pagewatch_config.HUTS:
        if not plan.wants(hut.night, hut.id):
            continue
        sources = [p for p in pagewatch_config.PAGES if p.hut == hut.id]
        checks = [manual.get("pages", {}).get(p.id, {}) for p in sources]
        if not any(checks):
            continue
        site = next((p for p in sources if p.label == "hut website"), sources[0])
        result = "Booking notice · verify on site" if any(c.get("open_matches") for c in checks) else "No booking notice"
        if not all(c and not c.get("consecutive_failures") for c in checks):
            result = "Unknown · page check incomplete"
        checked = _t((manual.get("last_run") or {}).get("at"))
        rows.append(f"| {hut.night} | [{hut.name}]({site.url}) | {result} | {checked} | — |")
    text = [
        "# Hut availability for two",
        "",
        "Each result is a snapshot for a one-night stay. Check the timestamps before relying on it.",
        "The last alert column shows when the push service accepted a bed alert. It does not confirm a reservation.",
        "",
        "| Night | Booking site | Last result | Checked (UTC) | Last bed alert (UTC) |",
        "|---|---|---|---|---|",
        *sorted(rows),
        "",
        "See [booking announcements and manual checks](pages.json), [Nuvolau](nuvolau.json),",
        "[other inventory checks](beds.json) and [selected targets](../watch.json).",
    ]
    state.STATE_DIR.mkdir(parents=True, exist_ok=True)
    (state.STATE_DIR / "README.md").write_text("\n".join(text) + "\n")
