from __future__ import annotations

import csv
import json
import math
import re
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

from .config import Pipeline

EMAIL = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")


class ParseError(Exception):
    pass


@dataclass
class Loaded:
    file_format: str
    records: list[dict]
    columns: list[str]
    # CSV data starts on line 2 (line 1 is the header); JSON records are numbered from 1.
    first_row_number: int


def load_records(path: Path) -> Loaded:
    suffix = path.suffix.lower()
    try:
        if suffix == ".csv":
            with path.open("r", encoding="utf-8-sig", newline="") as handle:
                reader = csv.DictReader(handle)
                if not reader.fieldnames:
                    raise ParseError("The CSV file is empty: no header row")
                columns = [name.strip() for name in reader.fieldnames]
                records = [{(key or "").strip(): value for key, value in row.items()} for row in reader]
            return Loaded("csv", records, columns, 2)

        if suffix == ".json":
            with path.open("r", encoding="utf-8-sig") as handle:
                data = json.load(handle)
            if isinstance(data, dict):
                data = data.get("items", data.get("records", data))
            if not isinstance(data, list) or not all(isinstance(item, dict) for item in data):
                raise ParseError("JSON must be a list of objects, or an object with an 'items' or 'records' list")
            columns = sorted({key for item in data for key in item})
            return Loaded("json", [dict(item) for item in data], columns, 1)
    except UnicodeDecodeError as error:
        raise ParseError("The file is not UTF-8. Export it as UTF-8 (in Excel: CSV UTF-8)") from error
    except (OSError, json.JSONDecodeError, csv.Error) as error:
        raise ParseError(str(error)) from error
    raise ParseError("Only .csv and .json files are supported")


def _blank(value: object) -> bool:
    return value is None or str(value).strip() == ""


def _check(value: object, kind: str) -> tuple[bool, float | None]:
    """(is the value of this type, its number if it is numeric)."""
    text = str(value).strip()
    try:
        if kind == "integer":
            return True, float(int(text))
        if kind == "decimal":
            number = float(text.replace(",", "."))
            # float() happily reads "nan" and "inf", and NaN slips past any
            # "minimum" check because every comparison with it is False.
            return (math.isfinite(number), number if math.isfinite(number) else None)
        if kind == "date":
            datetime.strptime(text, "%Y-%m-%d")
            return True, None
        if kind == "email":
            return bool(EMAIL.match(text)), None
        if kind == "text":
            return True, None
    except (ValueError, TypeError):
        return False, None
    return False, None


TYPE_HINT = {
    "integer": "a whole number",
    "decimal": "a number",
    "date": "a date like 2026-08-01",
    "email": "an email address",
    "text": "text",
}


def _error(row_number, field, code, message, raw=None) -> dict:
    return {"row_number": row_number, "field_name": field, "error_code": code, "message": message, "raw_value": raw}


def validate(loaded: Loaded, pipeline: Pipeline) -> tuple[list[dict], list[dict], int]:
    """Returns (valid rows, errors, number of duplicate rows)."""
    records = loaded.records

    # Only required columns have to be present. An optional column that the
    # export leaves out used to send the whole file to quarantine.
    missing = [field.name for field in pipeline.fields if field.required and field.name not in loaded.columns]
    if missing:
        return [], [_error(None, name, "missing_column", f"Required column '{name}' is missing") for name in missing], 0

    # A header with no rows used to be "accepted": the classic silent failure
    # of a scheduled export that ran but returned nothing.
    if not records:
        return [], [_error(None, None, "empty_file", "The file has no data rows")], 0

    errors: list[dict] = []
    valid: list[dict] = []
    seen: dict[tuple, int] = {}
    duplicates = 0

    for index, row in enumerate(records):
        row_number = loaded.first_row_number + index
        row_errors = []
        for rule in pipeline.fields:
            value = row.get(rule.name)
            if _blank(value):
                if rule.required:
                    row_errors.append(_error(row_number, rule.name, "required", f"'{rule.name}' is empty", value))
                continue
            ok, number = _check(value, rule.type)
            if not ok:
                row_errors.append(
                    _error(row_number, rule.name, "invalid_type", f"'{rule.name}' must be {TYPE_HINT[rule.type]}", value)
                )
            elif number is not None and rule.minimum is not None and number < rule.minimum:
                row_errors.append(
                    _error(row_number, rule.name, "below_minimum", f"'{rule.name}' must be at least {rule.minimum:g}", value)
                )

        if pipeline.duplicate_key:
            key = tuple(str(row.get(name) or "").strip() for name in pipeline.duplicate_key)
            if all(key):  # a blank key is already reported as "required"
                if key in seen:
                    duplicates += 1
                    row_errors.append(
                        _error(
                            row_number,
                            ",".join(pipeline.duplicate_key),
                            "duplicate_row",
                            f"Same {' + '.join(pipeline.duplicate_key)} as row {seen[key]}",
                            " | ".join(key),
                        )
                    )
                else:
                    seen[key] = row_number

        if row_errors:
            errors.extend(row_errors)
        else:
            valid.append(row)
    return valid, errors, duplicates
