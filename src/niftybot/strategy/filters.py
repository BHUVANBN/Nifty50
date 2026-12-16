"""Filters for all intraday modes: entry window, event buffer, RBI/budget days,
intraday VIX jump pause."""

from __future__ import annotations

from datetime import datetime, time, timedelta

from niftybot.config import Settings

BLOCK_DAY_KINDS = {"rbi", "budget"}


def _event_dt(ev: dict, tz) -> datetime | None:
    d = ev.get("date")
    if d is None:
        return None
    if isinstance(d, str):
        d = datetime.fromisoformat(d).date()
    t = ev.get("time") or "00:00"
    hh, mm = map(int, str(t).split(":"))
    return datetime(d.year, d.month, d.day, hh, mm, tzinfo=tz)


def entry_blocked(s: Settings, now: datetime, vix_open: float | None = None,
                  vix_now: float | None = None) -> str | None:
    t = now.time()
    if not (s.schedule.entries_from <= t <= s.schedule.entries_until):
        return "outside entry window"
    buf = timedelta(minutes=s.filters.event_buffer_min)
    for ev in s.events:
        edt = _event_dt(ev, now.tzinfo)
        if edt is None:
            continue
        if ev.get("kind") in BLOCK_DAY_KINDS and edt.date() == now.date():
            return f"{ev.get('kind')} day"
        if ev.get("time") and abs(now - edt) <= buf:
            return f"within {s.filters.event_buffer_min} min of {ev.get('name', ev.get('kind'))}"
    if vix_open and vix_now and vix_now / vix_open - 1 > s.filters.vix_jump_pause:
        return "VIX jumped intraday"
    return None


def minutes(t: time) -> int:
    return t.hour * 60 + t.minute
