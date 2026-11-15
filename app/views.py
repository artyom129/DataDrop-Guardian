"""Shapes data for the HTML pages."""

from __future__ import annotations

from collections import Counter
from datetime import datetime, timezone

MAX_MAP_ROWS = 600


def when(value: str | None) -> str:
    if not value:
        return "·"
    try:
        moment = datetime.fromisoformat(value)
    except ValueError:
        return value
    return moment.astimezone(timezone.utc).strftime("%d %b %H:%M").lstrip("0")


def row_map(item: dict) -> dict:
    """One cell per data row: ok, bad or duplicate. Shows where in the file the trouble sits."""
    total = int(item.get("row_count") or 0)
    first = 1 if item.get("file_format") == "json" else 2
    marks: dict[int, str] = {}
    for error in item.get("errors", []):
        row = error.get("row_number")
        if row is None:
            continue
        # A row that has a real error and is also a duplicate shows as bad.
        if error["error_code"] == "duplicate_row":
            marks.setdefault(row, "dup")
        else:
            marks[row] = "bad"
    shown = min(total, MAX_MAP_ROWS)
    cells = [{"row": first + index, "state": marks.get(first + index, "ok")} for index in range(shown)]
    return {"cells": cells, "hidden": total - shown}


FLOW_HEIGHT = 168
CHANNELS = [
    ("accepted", "ok", "Accepted", "processed/"),
    ("quarantined", "bad", "Quarantined", "quarantine/"),
    ("duplicates", "dup", "Duplicates", "quarantine/"),
    ("failed", "fail", "Failed to read", "incoming/"),
]


def flow(stats: dict) -> dict:
    """Bands from the incoming pile to each outcome, thickness by file count."""
    total = stats.get("total", 0)
    channels = [(key, css, label, folder) for key, css, label, folder in CHANNELS if key != "failed" or stats.get("failed")]
    if not total:
        return {"total": 0, "bands": [], "rows": len(channels)}

    usable = FLOW_HEIGHT - 24
    widths = [max(stats.get(key, 0) / total * usable, 2 if stats.get(key, 0) else 0) for key, *_ in channels]
    top = (FLOW_HEIGHT - sum(widths)) / 2
    slot = FLOW_HEIGHT / len(channels)
    bands = []
    for index, ((key, css, label, folder), width) in enumerate(zip(channels, widths)):
        start = top + width / 2
        end = slot * index + slot / 2
        top += width
        bands.append(
            {
                "css": css,
                "label": label,
                "folder": folder,
                "count": stats.get(key, 0),
                "width": round(width, 2),
                "path": f"M0,{start:.1f} C100,{start:.1f} 100,{end:.1f} 200,{end:.1f}",
            }
        )
    return {"total": total, "bands": bands, "rows": len(channels)}


def errors_by_field(item: dict) -> list[dict]:
    counts = Counter(error.get("field_name") or "file" for error in item.get("errors", []))
    peak = max(counts.values(), default=1)
    return [{"field": field, "count": count, "share": count / peak} for field, count in counts.most_common()]
