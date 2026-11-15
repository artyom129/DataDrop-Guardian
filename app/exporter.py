from __future__ import annotations

import csv
from io import BytesIO, StringIO

import xlsxwriter

FIELDS = [
    "id", "filename", "pipeline_id", "status", "file_format", "row_count",
    "valid_rows", "invalid_rows", "duplicate_rows", "error_count",
    "message", "created_at", "completed_at", "final_path",
]

FORMULA_PREFIXES = ("=", "+", "-", "@", "\t", "\r")


def safe_cell(value):
    """Text from a file name or a file's content that starts like a formula stays text."""
    if isinstance(value, str) and value.startswith(FORMULA_PREFIXES):
        return "'" + value
    return value


def csv_bytes(rows) -> bytes:
    out = StringIO()
    writer = csv.DictWriter(out, fieldnames=FIELDS, extrasaction="ignore")
    writer.writeheader()
    for row in rows:
        writer.writerow({field: safe_cell(row.get(field)) for field in FIELDS})
    return out.getvalue().encode("utf-8-sig")


def xlsx_bytes(rows) -> bytes:
    stream = BytesIO()
    workbook = xlsxwriter.Workbook(stream, {"in_memory": True, "strings_to_formulas": False})
    sheet = workbook.add_worksheet("File audit")
    summary = workbook.add_worksheet("Summary")
    header = workbook.add_format({"bold": True, "font_color": "#FFFFFF", "bg_color": "#2B2620", "border": 1})
    good = workbook.add_format({"bg_color": "#E8F4EC", "font_color": "#1E6B43"})
    bad = workbook.add_format({"bg_color": "#FBE9E6", "font_color": "#A7321F"})
    warn = workbook.add_format({"bg_color": "#FBF1DC", "font_color": "#8A5A0B"})
    title = workbook.add_format({"bold": True, "font_size": 18})
    metric = workbook.add_format({"bold": True, "font_size": 20})

    for col, field in enumerate(FIELDS):
        sheet.write_string(0, col, field.replace("_", " ").capitalize(), header)
    for row_index, row in enumerate(rows, start=1):
        for col, field in enumerate(FIELDS):
            value = row.get(field)
            if isinstance(value, (int, float)) and not isinstance(value, bool):
                sheet.write_number(row_index, col, value)
            else:
                # write_string never turns "=HYPERLINK(...)" into a live formula.
                sheet.write_string(row_index, col, "" if value is None else str(value))
        status = row.get("status")
        sheet.set_row(row_index, None, good if status == "accepted" else warn if status == "duplicate" else bad)

    sheet.freeze_panes(1, 0)
    sheet.autofilter(0, 0, max(len(rows), 1), len(FIELDS) - 1)
    sheet.set_column(0, 0, 7)
    sheet.set_column(1, 4, 20)
    sheet.set_column(5, 9, 13)
    sheet.set_column(10, 10, 40)
    sheet.set_column(11, 13, 25)

    summary.write_string("A1", "DataDrop Guardian report", title)
    metrics = [
        ("Files", len(rows)),
        ("Accepted", sum(row.get("status") == "accepted" for row in rows)),
        ("Quarantined", sum(row.get("status") == "quarantined" for row in rows)),
        ("Duplicates", sum(row.get("status") == "duplicate" for row in rows)),
        ("Failed to process", sum(row.get("status") == "error" for row in rows)),
        ("Rows inspected", sum(int(row.get("row_count") or 0) for row in rows)),
    ]
    for index, (label, value) in enumerate(metrics, start=3):
        summary.write_string(index, 0, label, header)
        summary.write_number(index, 1, value, metric)
    summary.set_column("A:A", 24)
    summary.set_column("B:B", 18)
    workbook.close()
    return stream.getvalue()
