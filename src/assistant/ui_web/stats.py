"""Usage chart data: model requests per time bucket (table ``usage_log``)."""
from __future__ import annotations

from assistant.i18n import tr

from datetime import datetime, timedelta, timezone
from typing import Any

RANGES = ("day", "week", "month", "all")
MONTHS = ("янв", "фев", "мар", "апр", "мая", "июн", "июл", "авг", "сен", "окт", "ноя", "дек")
MONTHS_FULL = ("январь", "февраль", "март", "апрель", "май", "июнь", "июль", "август", "сентябрь", "октябрь",
               "ноябрь", "декабрь")
WEEKDAYS = ("пн", "вт", "ср", "чт", "пт", "сб", "вс")


def _day(d: datetime) -> str:
    return f"{d.day} {tr(MONTHS[d.month - 1])}"


def _next(start: datetime, step: str) -> datetime:
    if step == "hour":
        return start + timedelta(hours=1)
    if step == "day":
        return start + timedelta(days=1)
    if step == "week":
        return start + timedelta(days=7)
    return start.replace(year=start.year + start.month // 12, month=start.month % 12 + 1)


def _label(start: datetime, step: str) -> tuple[str, str]:
    """(short axis label, full label for the tooltip)."""
    if step == "hour":
        return f"{start:%H}:00", f"{_day(start)}, {start:%H}:00–{(start + timedelta(hours=1)):%H}:00"
    if step == "day":
        return _day(start), f"{tr(WEEKDAYS[start.weekday()])}, {_day(start)}"
    if step == "week":
        return _day(start), f"{_day(start)} – {_day(start + timedelta(days=6))}"
    return tr(MONTHS_FULL[start.month - 1]), f"{tr(MONTHS_FULL[start.month - 1])} {start.year}"


def usage(db: Any, period: str, now: datetime | None = None) -> dict[str, Any]:
    """Requests per bucket for «день / неделя / месяц / всё», in local time."""
    if period not in RANGES:
        period = "week"
    local = (now or datetime.now()).replace(tzinfo=None)
    midnight = local.replace(hour=0, minute=0, second=0, microsecond=0)
    if period == "day":
        step, start = "hour", local.replace(minute=0, second=0, microsecond=0) - timedelta(hours=23)
    elif period == "week":
        step, start = "day", midnight - timedelta(days=6)
    elif period == "month":
        step, start = "day", midnight - timedelta(days=29)
    else:
        first = _first(db) or midnight
        days = max(1, (midnight - first).days + 1)
        if days <= 45:
            step, start = "day", min(first, midnight - timedelta(days=6)).replace(hour=0, minute=0, second=0,
                                                                                  microsecond=0)
        elif days <= 210:
            step, start = "week", (midnight - timedelta(days=((days + 6) // 7) * 7 - 1))
        else:
            step, start = "month", first.replace(day=1, hour=0, minute=0, second=0, microsecond=0)

    starts = []
    cursor = start
    while cursor <= local:
        starts.append(cursor)
        cursor = _next(cursor, step)
    counts = [0] * len(starts)
    models: dict[str, int] = {}
    tokens = 0
    for created, model, used in _rows(db, start):
        index = _bucket(starts, created)
        if index < 0:
            continue
        counts[index] += 1
        tokens += used
        models[model] = models.get(model, 0) + 1
    points = []
    for begin, count in zip(starts, counts, strict=True):
        short, full = _label(begin, step)
        points.append({"label": short, "full": full, "value": count})
    ranked = sorted(models.items(), key=lambda kv: -kv[1])
    return {"range": period, "step": step, "points": points, "total": sum(counts), "tokens": tokens,
            "models": [{"model": m, "count": n} for m, n in ranked[:6]]}


def _bucket(starts: list[datetime], when: datetime) -> int:
    from bisect import bisect_right

    return bisect_right(starts, when) - 1


def _local(iso: str) -> datetime | None:
    try:
        value = datetime.fromisoformat(iso)
    except ValueError:
        return None
    if value.tzinfo is None:
        value = value.replace(tzinfo=timezone.utc)
    return value.astimezone().replace(tzinfo=None)


def _first(db: Any) -> datetime | None:
    row = db.execute("SELECT MIN(created_at) FROM usage_log").fetchone()
    return _local(str(row[0])) if row and row[0] else None


def _rows(db: Any, since: datetime) -> list[tuple[datetime, str, int]]:
    limit = since.astimezone(timezone.utc).isoformat(timespec="seconds")
    out = []
    for created, model, used in db.execute(
            "SELECT created_at, model, input_tokens + output_tokens FROM usage_log WHERE created_at >= ?",
            (limit,)).fetchall():
        when = _local(str(created))
        if when is not None:
            out.append((when, str(model), int(used or 0)))
    return out
