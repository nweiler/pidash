"""Pure-Python RFC 5545 iCalendar (.ics) parser with RRULE expansion and disk caching."""

from __future__ import annotations

import calendar as pycal
import hashlib
import re
import urllib.request
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta, timezone, tzinfo
from pathlib import Path
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from .config import CalendarConfig, CalendarFeedConfig
from .models import CalendarEvent, CalendarSnapshot

USER_AGENT = "pidash/0.1 (+https://raspberrypi.com)"

WEEKDAY_MAP: dict[str, int] = {
    "MO": 0,
    "TU": 1,
    "WE": 2,
    "TH": 3,
    "FR": 4,
    "SA": 5,
    "SU": 6,
}

# Common Windows timezone names emitted by Outlook / Microsoft 365 .ics feeds
WINDOWS_TZ_TO_IANA: dict[str, str] = {
    "UTC": "UTC",
    "GMT Standard Time": "Europe/London",
    "Greenwich Standard Time": "Atlantic/Reykjavik",
    "W. Europe Standard Time": "Europe/Berlin",
    "Romance Standard Time": "Europe/Paris",
    "Central European Standard Time": "Europe/Warsaw",
    "E. Europe Standard Time": "Europe/Bucharest",
    "Eastern Standard Time": "America/New_York",
    "US Eastern Standard Time": "America/Indiana/Indianapolis",
    "Central Standard Time": "America/Chicago",
    "Mountain Standard Time": "America/Denver",
    "US Mountain Standard Time": "America/Phoenix",
    "Pacific Standard Time": "America/Los_Angeles",
    "Alaskan Standard Time": "America/Anchorage",
    "Hawaiian Standard Time": "Pacific/Honolulu",
    "Atlantic Standard Time": "America/Halifax",
    "Newfoundland Standard Time": "America/St_Johns",
    "India Standard Time": "Asia/Kolkata",
    "Tokyo Standard Time": "Asia/Tokyo",
    "China Standard Time": "Asia/Shanghai",
    "AUS Eastern Standard Time": "Australia/Sydney",
    "New Zealand Standard Time": "Pacific/Auckland",
}

_DURATION_RE = re.compile(
    r"^(?P<sign>[+-])?P(?:(?P<weeks>\d+)W)?(?:(?P<days>\d+)D)?"
    r"(?:T(?:(?P<hours>\d+)H)?(?:(?P<minutes>\d+)M)?(?:(?P<seconds>\d+)S)?)?$"
)
_BYDAY_RE = re.compile(r"^(?P<ord>[+-]?\d+)?(?P<day>MO|TU|WE|TH|FR|SA|SU)$")


def unfold_ics_lines(raw_text: str) -> list[str]:
    """Unfold RFC 5545 folded lines (CRLF/LF followed by space or tab)."""
    normalized = raw_text.replace("\r\n", "\n").replace("\r", "\n")
    lines: list[str] = []
    for line in normalized.split("\n"):
        if line.startswith((" ", "\t")) and lines:
            lines[-1] += line[1:]
        else:
            lines.append(line)
    return lines


def unescape_ics_text(value: str) -> str:
    """Unescape RFC 5545 TEXT escape sequences."""
    out: list[str] = []
    i = 0
    n = len(value)
    while i < n:
        ch = value[i]
        if ch == "\\" and i + 1 < n:
            nxt = value[i + 1]
            if nxt in ("n", "N"):
                out.append(" ")
            elif nxt in ("\\", ",", ";"):
                out.append(nxt)
            else:
                out.append(nxt)
            i += 2
        else:
            out.append(ch)
            i += 1
    return "".join(out).strip()


def _parse_content_line(line: str) -> tuple[str, dict[str, str], str] | None:
    """Parse 'NAME;PARAM1=VAL1;PARAM2="VAL2":VALUE' into (name, params, value)."""
    in_quotes = False
    colon_idx = -1
    for idx, ch in enumerate(line):
        if ch == '"':
            in_quotes = not in_quotes
        elif ch == ":" and not in_quotes:
            colon_idx = idx
            break
    if colon_idx <= 0:
        return None
    left = line[:colon_idx]
    value = line[colon_idx + 1 :]

    parts: list[str] = []
    buf: list[str] = []
    in_quotes = False
    for ch in left:
        if ch == '"':
            in_quotes = not in_quotes
        elif ch == ";" and not in_quotes:
            parts.append("".join(buf))
            buf = []
        else:
            buf.append(ch)
    parts.append("".join(buf))

    name = parts[0].strip().upper()
    params: dict[str, str] = {}
    for p in parts[1:]:
        if "=" in p:
            k, v = p.split("=", 1)
            params[k.strip().upper()] = v.strip().strip('"')
    return name, params, value


def _resolve_ics_tz(tzid: str | None, fallback_tz: tzinfo) -> tzinfo:
    if not tzid:
        return fallback_tz
    cleaned = tzid.strip().strip('"')
    mapped = WINDOWS_TZ_TO_IANA.get(cleaned, cleaned)
    try:
        return ZoneInfo(mapped)
    except ZoneInfoNotFoundError:
        # Handle "/freeassociation.sourceforge.net/Tzfile/America/New_York" style TZIDs
        for part_count in (2, 3):
            pieces = mapped.split("/")
            if len(pieces) >= part_count:
                candidate = "/".join(pieces[-part_count:])
                try:
                    return ZoneInfo(candidate)
                except ZoneInfoNotFoundError:
                    pass
        return fallback_tz


def _parse_ics_datetime(
    value: str,
    params: dict[str, str],
    display_tz: tzinfo,
) -> tuple[datetime, bool]:
    """Parse an iCal DATE or DATE-TIME value, returning (aware_dt_in_origin_tz, is_all_day)."""
    raw = value.strip()
    is_date_only = params.get("VALUE", "").upper() == "DATE" or (len(raw) == 8 and raw.isdigit())
    if is_date_only:
        d = date(int(raw[0:4]), int(raw[4:6]), int(raw[6:8]))
        return datetime.combine(d, time.min, tzinfo=display_tz), True

    if raw.endswith("Z"):
        dt_naive = datetime.strptime(raw[:-1], "%Y%m%dT%H%M%S")
        return dt_naive.replace(tzinfo=timezone.utc), False

    if "T" in raw:
        fmt = "%Y%m%dT%H%M%S" if len(raw) >= 15 else "%Y%m%dT%H%M"
        dt_naive = datetime.strptime(raw[:15], fmt)
        tz = _resolve_ics_tz(params.get("TZID"), display_tz)
        return dt_naive.replace(tzinfo=tz), False

    d = date(int(raw[0:4]), int(raw[4:6]), int(raw[6:8]))
    return datetime.combine(d, time.min, tzinfo=display_tz), True


def _parse_duration(value: str) -> timedelta:
    m = _DURATION_RE.match(value.strip().upper())
    if not m:
        return timedelta(hours=1)
    sign = -1 if m.group("sign") == "-" else 1
    td = timedelta(
        weeks=int(m.group("weeks") or 0),
        days=int(m.group("days") or 0),
        hours=int(m.group("hours") or 0),
        minutes=int(m.group("minutes") or 0),
        seconds=int(m.group("seconds") or 0),
    )
    return sign * td


@dataclass
class _RawVEvent:
    uid: str
    summary: str
    location: str
    status: str
    dtstart: datetime
    dtend: datetime
    all_day: bool
    rrule: str | None
    exdates: set[datetime]
    recurrence_id: datetime | None


def _parse_rrule_dict(rrule_str: str) -> dict[str, str]:
    result: dict[str, str] = {}
    for token in rrule_str.strip().split(";"):
        if "=" in token:
            k, v = token.split("=", 1)
            result[k.strip().upper()] = v.strip().upper()
    return result


def _parse_until(until_str: str, origin_tz: tzinfo, display_tz: tzinfo) -> datetime:
    dt, is_date = _parse_ics_datetime(until_str, {}, display_tz)
    if is_date:
        return dt.replace(hour=23, minute=59, second=59)
    if dt.tzinfo is timezone.utc:
        return dt
    return dt.replace(tzinfo=origin_tz)


def _month_nth_weekdays(year: int, month: int, byday_specs: list[str]) -> list[date]:
    """Return sorted dates in (year, month) matching BYDAY specs like '2TU', '-1FR', 'MO'."""
    days_in_month = pycal.monthrange(year, month)[1]
    by_wd: dict[int, list[date]] = {w: [] for w in range(7)}
    for day_num in range(1, days_in_month + 1):
        d = date(year, month, day_num)
        by_wd[d.weekday()].append(d)

    matched: set[date] = set()
    for spec in byday_specs:
        m = _BYDAY_RE.match(spec)
        if not m:
            continue
        wd = WEEKDAY_MAP[m.group("day")]
        candidates = by_wd[wd]
        ord_str = m.group("ord")
        if not ord_str:
            matched.update(candidates)
        else:
            idx = int(ord_str)
            if idx > 0 and idx <= len(candidates):
                matched.add(candidates[idx - 1])
            elif idx < 0 and abs(idx) <= len(candidates):
                matched.add(candidates[idx])
    return sorted(matched)


def _make_occurrence(base_dt: datetime, occ_date: date) -> datetime:
    """Combine occ_date with base_dt's wall-clock time preserving its timezone (handles DST)."""
    return datetime.combine(occ_date, base_dt.timetz().replace(tzinfo=None), tzinfo=base_dt.tzinfo)


def _expand_rrule(
    ev: _RawVEvent,
    window_start: datetime,
    window_end: datetime,
    display_tz: tzinfo,
) -> list[datetime]:
    """Expand an event's RRULE into start datetimes intersecting [window_start, window_end]."""
    assert ev.rrule is not None
    rules = _parse_rrule_dict(ev.rrule)
    freq = rules.get("FREQ")
    if freq not in ("DAILY", "WEEKLY", "MONTHLY", "YEARLY"):
        return [ev.dtstart]

    interval = max(1, int(rules.get("INTERVAL", "1")))
    count = int(rules["COUNT"]) if "COUNT" in rules and rules["COUNT"].isdigit() else None
    until_dt: datetime | None = None
    if "UNTIL" in rules:
        try:
            until_dt = _parse_until(rules["UNTIL"], ev.dtstart.tzinfo or display_tz, display_tz)
        except ValueError:
            until_dt = None

    duration = max(ev.dtend - ev.dtstart, timedelta(0))
    # Earliest start that could still overlap window_start
    effective_window_start = window_start - duration - timedelta(days=1)
    effective_end = window_end
    if until_dt is not None and until_dt.astimezone(display_tz) < effective_end:
        effective_end = until_dt.astimezone(display_tz)

    if ev.dtstart.astimezone(display_tz) > effective_end:
        return []

    byday = [s.strip() for s in rules.get("BYDAY", "").split(",") if s.strip()]
    bymonthday = [
        int(x) for x in rules.get("BYMONTHDAY", "").split(",") if x.strip().lstrip("+-").isdigit()
    ]
    bymonth = [int(x) for x in rules.get("BYMONTH", "").split(",") if x.strip().isdigit()]

    results: list[datetime] = []
    emitted = 0
    max_iterations = 20000

    def accept(candidate: datetime) -> bool:
        """Record candidate if >= dtstart and <= effective_end. Return False to stop iteration."""
        nonlocal emitted
        if candidate < ev.dtstart:
            return True
        if until_dt is not None and candidate.astimezone(timezone.utc) > until_dt.astimezone(timezone.utc):
            return False
        if candidate.astimezone(display_tz) > effective_end:
            return False
        emitted += 1
        if candidate.astimezone(display_tz) >= effective_window_start:
            results.append(candidate)
        if count is not None and emitted >= count:
            return False
        return True

    start_date = ev.dtstart.date()
    win_start_date = effective_window_start.date()

    if freq == "DAILY":
        cur = start_date
        # Fast-forward if no COUNT
        if count is None and cur < win_start_date:
            delta_days = (win_start_date - cur).days
            steps = delta_days // interval
            cur = cur + timedelta(days=steps * interval)
        allowed_wds = {WEEKDAY_MAP[s[-2:]] for s in byday if s[-2:] in WEEKDAY_MAP} if byday else None
        for _ in range(max_iterations):
            if allowed_wds is None or cur.weekday() in allowed_wds:
                if not accept(_make_occurrence(ev.dtstart, cur)):
                    break
            elif _make_occurrence(ev.dtstart, cur).astimezone(display_tz) > effective_end:
                break
            cur += timedelta(days=interval)

    elif freq == "WEEKLY":
        target_wds = (
            sorted({WEEKDAY_MAP[s[-2:]] for s in byday if s[-2:] in WEEKDAY_MAP})
            if byday
            else [start_date.weekday()]
        )
        # Anchor Monday of the start week
        week_monday = start_date - timedelta(days=start_date.weekday())
        if count is None and week_monday < win_start_date - timedelta(days=7):
            delta_weeks = (win_start_date - week_monday).days // 7
            steps = max(0, (delta_weeks - 1) // interval)
            week_monday += timedelta(weeks=steps * interval)
        for _ in range(max_iterations):
            stop = False
            for wd in target_wds:
                cand_date = week_monday + timedelta(days=wd)
                if cand_date < start_date:
                    continue
                if not accept(_make_occurrence(ev.dtstart, cand_date)):
                    stop = True
                    break
            if stop:
                break
            week_monday += timedelta(weeks=interval)
            if _make_occurrence(ev.dtstart, week_monday).astimezone(display_tz) > effective_end:
                break

    elif freq == "MONTHLY":
        year, month = start_date.year, start_date.month
        if count is None and date(year, month, 1) < date(win_start_date.year, win_start_date.month, 1):
            total_months = (win_start_date.year - year) * 12 + (win_start_date.month - month)
            steps = max(0, (total_months - 1) // interval)
            m_idx = (year * 12 + (month - 1)) + steps * interval
            year, month = divmod(m_idx, 12)
            month += 1
        for _ in range(max_iterations):
            days_in_m = pycal.monthrange(year, month)[1]
            if byday:
                cand_dates = _month_nth_weekdays(year, month, byday)
            else:
                target_days = bymonthday if bymonthday else [start_date.day]
                cand_dates = []
                for md in sorted(target_days):
                    actual_day = md if md > 0 else days_in_m + 1 + md
                    if 1 <= actual_day <= days_in_m:
                        cand_dates.append(date(year, month, actual_day))
            stop = False
            for cd in cand_dates:
                if cd < start_date:
                    continue
                if not accept(_make_occurrence(ev.dtstart, cd)):
                    stop = True
                    break
            if stop:
                break
            m_idx = (year * 12 + (month - 1)) + interval
            year, month = divmod(m_idx, 12)
            month += 1
            if date(year, month, 1) > effective_end.date() + timedelta(days=1):
                break

    elif freq == "YEARLY":
        year = start_date.year
        months = sorted(bymonth) if bymonth else [start_date.month]
        if count is None and year < win_start_date.year - 1:
            steps = max(0, (win_start_date.year - 1 - year) // interval)
            year += steps * interval
        for _ in range(max_iterations):
            stop = False
            for m_num in months:
                if not (1 <= m_num <= 12):
                    continue
                days_in_m = pycal.monthrange(year, m_num)[1]
                if byday:
                    cand_dates = _month_nth_weekdays(year, m_num, byday)
                else:
                    target_days = bymonthday if bymonthday else [start_date.day]
                    cand_dates = []
                    for md in sorted(target_days):
                        actual_day = md if md > 0 else days_in_m + 1 + md
                        if 1 <= actual_day <= days_in_m:
                            cand_dates.append(date(year, m_num, actual_day))
                for cd in cand_dates:
                    if cd < start_date:
                        continue
                    if not accept(_make_occurrence(ev.dtstart, cd)):
                        stop = True
                        break
                if stop:
                    break
            if stop:
                break
            year += interval
            if year > effective_end.year + 1:
                break

    return results


def parse_ics_events(
    ics_text: str,
    calendar_name: str,
    color: str,
    window_start: datetime,
    window_end: datetime,
    display_tz: tzinfo,
) -> list[CalendarEvent]:
    """Parse an .ics string and expand events overlapping [window_start, window_end]."""
    lines = unfold_ics_lines(ics_text)
    raw_events: list[_RawVEvent] = []
    in_vevent = False
    in_subcomponent = 0
    props: list[tuple[str, dict[str, str], str]] = []

    for line in lines:
        stripped = line.strip()
        upper = stripped.upper()
        if upper == "BEGIN:VEVENT":
            in_vevent = True
            in_subcomponent = 0
            props = []
            continue
        if upper == "END:VEVENT" and in_vevent:
            in_vevent = False
            parsed = _build_raw_vevent(props, display_tz)
            if parsed is not None:
                raw_events.append(parsed)
            continue
        if not in_vevent:
            continue
        if upper.startswith("BEGIN:"):
            in_subcomponent += 1
            continue
        if upper.startswith("END:"):
            in_subcomponent = max(0, in_subcomponent - 1)
            continue
        if in_subcomponent > 0:
            # Skip VALARM and nested subcomponents
            continue
        parsed_line = _parse_content_line(line)
        if parsed_line is not None:
            props.append(parsed_line)

    # Track RECURRENCE-ID overrides (including cancelled single instances) per UID
    overridden: dict[str, set[datetime]] = {}
    for ev in raw_events:
        if ev.recurrence_id is not None and ev.uid:
            overridden.setdefault(ev.uid, set()).add(ev.recurrence_id.astimezone(timezone.utc))

    output: list[CalendarEvent] = []
    for ev in raw_events:
        if ev.status == "CANCELLED":
            continue
        duration = max(ev.dtend - ev.dtstart, timedelta(days=1) if ev.all_day else timedelta(0))

        if ev.rrule:
            starts = _expand_rrule(ev, window_start, window_end, display_tz)
            excluded_utc = {ex.astimezone(timezone.utc) for ex in ev.exdates}
            excluded_dates = {ex.astimezone(display_tz).date() for ex in ev.exdates}
            override_set = overridden.get(ev.uid, set())
        else:
            starts = [ev.dtstart]
            excluded_utc = set()
            excluded_dates = set()
            override_set = set()

        for occ_start in starts:
            occ_utc = occ_start.astimezone(timezone.utc)
            if occ_utc in excluded_utc or occ_utc in override_set:
                continue
            if ev.all_day and occ_start.astimezone(display_tz).date() in excluded_dates:
                continue

            local_start = occ_start.astimezone(display_tz)
            if ev.all_day:
                local_start = datetime.combine(local_start.date(), time.min, tzinfo=display_tz)
                local_end = local_start + duration
            else:
                local_end = (occ_start + duration).astimezone(display_tz)

            # Check overlap with [window_start, window_end]
            effective_end = local_end if local_end > local_start else local_start + timedelta(minutes=1)
            if effective_end <= window_start or local_start >= window_end:
                continue

            output.append(
                CalendarEvent(
                    uid=f"{ev.uid}@{local_start.isoformat()}",
                    summary=ev.summary or "(No Title)",
                    start=local_start,
                    end=local_end,
                    all_day=ev.all_day,
                    calendar_name=calendar_name,
                    color=color,
                    location=ev.location,
                )
            )

    output.sort(key=lambda e: (e.start, not e.all_day, e.summary.lower()))
    return output


def _build_raw_vevent(
    props: list[tuple[str, dict[str, str], str]],
    display_tz: tzinfo,
) -> _RawVEvent | None:
    uid = ""
    summary = ""
    location = ""
    status = ""
    dtstart: datetime | None = None
    dtend: datetime | None = None
    duration: timedelta | None = None
    all_day = False
    rrule: str | None = None
    exdates: set[datetime] = set()
    recurrence_id: datetime | None = None

    for name, params, value in props:
        try:
            if name == "UID":
                uid = value.strip()
            elif name == "SUMMARY":
                summary = unescape_ics_text(value)
            elif name == "LOCATION":
                location = unescape_ics_text(value)
            elif name == "STATUS":
                status = value.strip().upper()
            elif name == "DTSTART":
                dtstart, all_day = _parse_ics_datetime(value, params, display_tz)
            elif name == "DTEND":
                dtend, _ = _parse_ics_datetime(value, params, display_tz)
            elif name == "DURATION":
                duration = _parse_duration(value)
            elif name == "RRULE":
                rrule = value.strip()
            elif name == "RECURRENCE-ID":
                recurrence_id, _ = _parse_ics_datetime(value, params, display_tz)
            elif name == "EXDATE":
                for item in value.split(","):
                    if item.strip():
                        ex_dt, _ = _parse_ics_datetime(item.strip(), params, display_tz)
                        exdates.add(ex_dt)
        except ValueError:
            continue

    if dtstart is None:
        return None
    if dtend is None:
        if duration is not None:
            dtend = dtstart + duration
        else:
            dtend = dtstart + (timedelta(days=1) if all_day else timedelta(hours=1))
    if dtend < dtstart:
        dtend = dtstart
    return _RawVEvent(
        uid=uid,
        summary=summary,
        location=location,
        status=status,
        dtstart=dtstart,
        dtend=dtend,
        all_day=all_day,
        rrule=rrule,
        exdates=exdates,
        recurrence_id=recurrence_id,
    )


def _feed_cache_path(cache_dir: Path, url: str) -> Path:
    digest = hashlib.sha256(url.encode("utf-8")).hexdigest()[:16]
    return cache_dir / f"cal_{digest}.ics"


def _load_feed_text(feed: CalendarFeedConfig, cache_dir: Path, timeout: float = 12.0) -> tuple[str, bool]:
    """Return (ics_text, is_stale). Reads local files or fetches HTTP(S)/webcal with disk cache."""
    url = feed.url.strip()
    if url.startswith("webcal://"):
        url = "https://" + url[len("webcal://") :]

    if url.startswith("file://"):
        local_path = Path(url[len("file://") :]).expanduser()
        return local_path.read_text(encoding="utf-8", errors="replace"), False
    if not url.startswith(("http://", "https://")):
        local_path = Path(url).expanduser()
        return local_path.read_text(encoding="utf-8", errors="replace"), False

    cache_file = _feed_cache_path(cache_dir, feed.url)
    try:
        req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw_bytes = resp.read()
        text = raw_bytes.decode("utf-8", errors="replace")
        try:
            cache_dir.mkdir(parents=True, exist_ok=True)
            cache_file.write_text(text, encoding="utf-8")
        except OSError:
            pass
        return text, False
    except Exception:
        if cache_file.is_file():
            return cache_file.read_text(encoding="utf-8", errors="replace"), True
        raise


def fetch_calendars(
    cfg: CalendarConfig,
    tz: tzinfo,
    cache_dir: Path,
    now: datetime | None = None,
    timeout: float = 12.0,
) -> CalendarSnapshot:
    """Fetch and merge all configured iCalendar feeds into a CalendarSnapshot."""
    current_now = now or datetime.now(tz)
    today = current_now.date()
    # Ensure grid view covers the full rolling multi-week grid (including earlier days this week)
    if cfg.view == "grid":
        offset_from_start = (today.weekday() + 1) % 7 if cfg.week_start == "sunday" else today.weekday()
        start_day = today - timedelta(days=offset_from_start)
        span_days = max(cfg.days_ahead + offset_from_start, cfg.grid_weeks * 7)
    else:
        start_day = today
        # Always fetch at least 21 days so toggling live to grid view ('v') immediately has events
        span_days = max(cfg.days_ahead, cfg.grid_weeks * 7)
    window_start = datetime.combine(start_day, time.min, tzinfo=tz)
    window_end = window_start + timedelta(days=span_days)

    all_events: list[CalendarEvent] = []
    errors: list[str] = []
    any_stale = False
    feed_meta = tuple((f.name, f.color) for f in cfg.feeds)

    for feed in cfg.feeds:
        try:
            text, is_stale = _load_feed_text(feed, cache_dir=cache_dir, timeout=timeout)
            if is_stale:
                any_stale = True
                errors.append(f"{feed.name}: cached (offline)")
            events = parse_ics_events(
                ics_text=text,
                calendar_name=feed.name,
                color=feed.color,
                window_start=window_start,
                window_end=window_end,
                display_tz=tz,
            )
            all_events.extend(events)
        except Exception as exc:
            errors.append(f"{feed.name}: {exc.__class__.__name__}")
            any_stale = True

    all_events.sort(key=lambda e: (e.start, not e.all_day, e.summary.lower()))
    return CalendarSnapshot(
        fetched_at=current_now,
        events=tuple(all_events[: cfg.max_events]),
        feed_names=feed_meta,
        stale=any_stale,
        errors=tuple(errors),
    )


def make_demo_calendar(tz: tzinfo) -> CalendarSnapshot:
    """Create realistic sample multi-calendar events across 3 weeks for --demo mode."""
    now = datetime.now(tz)
    today = now.date()

    def dt_at(day_offset: int, hour: int, minute: int = 0) -> datetime:
        return datetime.combine(today + timedelta(days=day_offset), time(hour, minute), tzinfo=tz)

    # Include a past event, an active NOW event, and an upcoming event today
    now_start = (now - timedelta(minutes=35)).replace(second=0, microsecond=0)
    if now_start.date() != today:
        now_start = datetime.combine(today, time(0, 0), tzinfo=tz)
    now_end = min(
        now_start + timedelta(minutes=90),
        datetime.combine(today, time(23, 45), tzinfo=tz),
    )
    past_start = max(
        datetime.combine(today, time(0, 0), tzinfo=tz),
        now_start - timedelta(minutes=90),
    )
    past_end = past_start + timedelta(minutes=45)
    later_start = min(
        now_end + timedelta(hours=2),
        datetime.combine(today, time(22, 30), tzinfo=tz),
    )
    later_end = min(
        later_start + timedelta(minutes=90),
        datetime.combine(today, time(23, 59), tzinfo=tz),
    )

    today_timed: list[CalendarEvent] = []
    if past_end <= now_start:
        today_timed.append(
            CalendarEvent(
                uid="demo-today-past",
                summary="Coffee & Planning",
                start=past_start,
                end=past_end,
                all_day=False,
                calendar_name="Personal",
                color="cyan",
                location="Kitchen",
            )
        )
    today_timed.append(
        CalendarEvent(
            uid="demo-today-now",
            summary="Farmers Market",
            start=now_start,
            end=now_end,
            all_day=False,
            calendar_name="Personal",
            color="cyan",
            location="Ballard Ave",
        )
    )
    if later_start > now_end:
        today_timed.append(
            CalendarEvent(
                uid="demo-today-later",
                summary="Family Dinner",
                start=later_start,
                end=later_end,
                all_day=False,
                calendar_name="Family",
                color="green",
                location="Mom's House",
            )
        )

    events = (
        CalendarEvent(
            uid="demo-allday-1",
            summary="Winter Break",
            start=datetime.combine(today, time.min, tzinfo=tz),
            end=datetime.combine(today + timedelta(days=2), time.min, tzinfo=tz),
            all_day=True,
            calendar_name="Family",
            color="green",
        ),
        *today_timed,
        CalendarEvent(
            uid="demo-tom-1",
            summary="Dentist Appointment",
            start=dt_at(1, 10, 0),
            end=dt_at(1, 10, 45),
            all_day=False,
            calendar_name="Personal",
            color="cyan",
            location="Downtown Dental",
        ),
        CalendarEvent(
            uid="demo-tom-2",
            summary="Sprint Review",
            start=dt_at(1, 13, 0),
            end=dt_at(1, 14, 0),
            all_day=False,
            calendar_name="Work",
            color="yellow",
        ),
        CalendarEvent(
            uid="demo-d2-1",
            summary="Soccer Practice",
            start=dt_at(2, 16, 30),
            end=dt_at(2, 18, 0),
            all_day=False,
            calendar_name="Family",
            color="green",
            location="Woodland Park",
        ),
        CalendarEvent(
            uid="demo-d3-1",
            summary="Trash & Recycling",
            start=datetime.combine(today + timedelta(days=3), time.min, tzinfo=tz),
            end=datetime.combine(today + timedelta(days=4), time.min, tzinfo=tz),
            all_day=True,
            calendar_name="Home",
            color="magenta",
        ),
        CalendarEvent(
            uid="demo-d3-2",
            summary="Gym — Upper Body",
            start=dt_at(3, 17, 30),
            end=dt_at(3, 18, 30),
            all_day=False,
            calendar_name="Personal",
            color="cyan",
        ),
        CalendarEvent(
            uid="demo-d4-1",
            summary="Flight to Portland",
            start=dt_at(4, 8, 15),
            end=dt_at(4, 9, 25),
            all_day=False,
            calendar_name="Family",
            color="green",
            location="SEA Terminal N",
        ),
        CalendarEvent(
            uid="demo-d6-1",
            summary="Book Club",
            start=dt_at(6, 19, 0),
            end=dt_at(6, 20, 30),
            all_day=False,
            calendar_name="Personal",
            color="cyan",
        ),
        CalendarEvent(
            uid="demo-d8-1",
            summary="Team Offsite",
            start=datetime.combine(today + timedelta(days=8), time.min, tzinfo=tz),
            end=datetime.combine(today + timedelta(days=10), time.min, tzinfo=tz),
            all_day=True,
            calendar_name="Work",
            color="yellow",
        ),
        CalendarEvent(
            uid="demo-d9-1",
            summary="Pediatrician Checkup",
            start=dt_at(9, 11, 0),
            end=dt_at(9, 12, 0),
            all_day=False,
            calendar_name="Family",
            color="green",
        ),
        CalendarEvent(
            uid="demo-d10-1",
            summary="Trash & Recycling",
            start=datetime.combine(today + timedelta(days=10), time.min, tzinfo=tz),
            end=datetime.combine(today + timedelta(days=11), time.min, tzinfo=tz),
            all_day=True,
            calendar_name="Home",
            color="magenta",
        ),
        CalendarEvent(
            uid="demo-d12-1",
            summary="Date Night",
            start=dt_at(12, 18, 30),
            end=dt_at(12, 21, 0),
            all_day=False,
            calendar_name="Family",
            color="green",
        ),
        CalendarEvent(
            uid="demo-d15-1",
            summary="Quarterly Planning",
            start=dt_at(15, 9, 30),
            end=dt_at(15, 11, 30),
            all_day=False,
            calendar_name="Work",
            color="yellow",
        ),
        CalendarEvent(
            uid="demo-d17-1",
            summary="Alex's Birthday",
            start=datetime.combine(today + timedelta(days=17), time.min, tzinfo=tz),
            end=datetime.combine(today + timedelta(days=18), time.min, tzinfo=tz),
            all_day=True,
            calendar_name="Family",
            color="green",
        ),
    )
    return CalendarSnapshot(
        fetched_at=now,
        events=events,
        feed_names=(("Personal", "cyan"), ("Family", "green"), ("Work", "yellow"), ("Home", "magenta")),
        stale=False,
        errors=(),
    )
