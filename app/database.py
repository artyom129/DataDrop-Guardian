from __future__ import annotations

import sqlite3
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterator

SCHEMA = """
CREATE TABLE IF NOT EXISTS files(
 id INTEGER PRIMARY KEY AUTOINCREMENT,
 filename TEXT NOT NULL,
 pipeline_id TEXT,
 fingerprint TEXT NOT NULL,
 status TEXT NOT NULL,
 file_format TEXT,
 row_count INTEGER NOT NULL DEFAULT 0,
 valid_rows INTEGER NOT NULL DEFAULT 0,
 invalid_rows INTEGER NOT NULL DEFAULT 0,
 duplicate_rows INTEGER NOT NULL DEFAULT 0,
 error_count INTEGER NOT NULL DEFAULT 0,
 message TEXT,
 original_path TEXT NOT NULL,
 final_path TEXT,
 created_at TEXT NOT NULL,
 completed_at TEXT
);
CREATE INDEX IF NOT EXISTS idx_files_status ON files(status);
CREATE INDEX IF NOT EXISTS idx_files_fingerprint ON files(fingerprint, status);
CREATE TABLE IF NOT EXISTS errors(
 id INTEGER PRIMARY KEY AUTOINCREMENT,
 file_id INTEGER NOT NULL,
 row_number INTEGER,
 field_name TEXT,
 error_code TEXT NOT NULL,
 message TEXT NOT NULL,
 raw_value TEXT,
 FOREIGN KEY(file_id) REFERENCES files(id)
);
CREATE INDEX IF NOT EXISTS idx_errors_file ON errors(file_id);
"""

STATUSES = ("accepted", "quarantined", "duplicate", "error")


def now() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


@contextmanager
def connect(path) -> Iterator[sqlite3.Connection]:
    # sqlite3's own "with" commits but never closes the connection.
    conn = sqlite3.connect(path, timeout=15)
    conn.row_factory = sqlite3.Row
    try:
        with conn:
            yield conn
    finally:
        conn.close()


def init_db(path) -> None:
    Path(path).parent.mkdir(parents=True, exist_ok=True)
    with connect(path) as conn:
        conn.execute("PRAGMA journal_mode=WAL")
        conn.executescript(SCHEMA)


def add_file(path, filename, pipeline_id, fingerprint, original_path, file_format=None) -> int:
    with connect(path) as conn:
        cursor = conn.execute(
            """INSERT INTO files(filename,pipeline_id,fingerprint,status,file_format,original_path,created_at)
               VALUES(?,?,?,'processing',?,?,?)""",
            (filename, pipeline_id, fingerprint, file_format, original_path, now()),
        )
        return int(cursor.lastrowid)


def finish_file(path, file_id, **values) -> None:
    with connect(path) as conn:
        conn.execute(
            """UPDATE files SET status=?,file_format=?,row_count=?,valid_rows=?,invalid_rows=?,
               duplicate_rows=?,error_count=?,message=?,final_path=?,completed_at=? WHERE id=?""",
            (
                values["status"],
                values.get("file_format"),
                values.get("row_count", 0),
                values.get("valid_rows", 0),
                values.get("invalid_rows", 0),
                values.get("duplicate_rows", 0),
                values.get("error_count", 0),
                values.get("message", ""),
                values.get("final_path"),
                now(),
                file_id,
            ),
        )


def add_errors(path, file_id, errors) -> None:
    if not errors:
        return
    with connect(path) as conn:
        conn.executemany(
            """INSERT INTO errors(file_id,row_number,field_name,error_code,message,raw_value)
               VALUES(?,?,?,?,?,?)""",
            [
                (
                    file_id,
                    error.get("row_number"),
                    error.get("field_name"),
                    error["error_code"],
                    error["message"],
                    None if error.get("raw_value") is None else str(error.get("raw_value"))[:500],
                )
                for error in errors
            ],
        )


def accepted_file_with(path, fingerprint) -> dict | None:
    with connect(path) as conn:
        row = conn.execute(
            "SELECT id, filename, completed_at FROM files WHERE fingerprint=? AND status='accepted' ORDER BY id LIMIT 1",
            (fingerprint,),
        ).fetchone()
    return dict(row) if row else None


def list_files(path, status=None, query=None, limit=200) -> list[dict[str, Any]]:
    clauses, params = [], []
    if status:
        clauses.append("status=?")
        params.append(status)
    if query:
        # % and _ typed into the search box are literal characters.
        escaped = query.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
        clauses.append("(filename LIKE ? ESCAPE '\\' OR message LIKE ? ESCAPE '\\')")
        params.extend([f"%{escaped}%", f"%{escaped}%"])
    where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
    params.append(limit)
    with connect(path) as conn:
        rows = conn.execute(f"SELECT * FROM files {where} ORDER BY id DESC LIMIT ?", params).fetchall()
    return [dict(row) for row in rows]


def get_file(path, file_id) -> dict[str, Any] | None:
    with connect(path) as conn:
        row = conn.execute("SELECT * FROM files WHERE id=?", (file_id,)).fetchone()
        if not row:
            return None
        item = dict(row)
        item["errors"] = [
            dict(error)
            for error in conn.execute(
                "SELECT * FROM errors WHERE file_id=? ORDER BY row_number IS NOT NULL, row_number, id", (file_id,)
            ).fetchall()
        ]
    return item


def stats(path) -> dict[str, Any]:
    with connect(path) as conn:
        row = conn.execute(
            """SELECT COUNT(*) AS total,
                      SUM(status='accepted') AS accepted,
                      SUM(status='quarantined') AS quarantined,
                      SUM(status='duplicate') AS duplicates,
                      SUM(status='error') AS failed,
                      COALESCE(SUM(row_count),0) AS rows,
                      COALESCE(SUM(CASE WHEN status='accepted' THEN row_count END),0) AS rows_accepted,
                      COALESCE(SUM(invalid_rows),0) AS rows_invalid
               FROM files WHERE status != 'processing'"""
        ).fetchone()
    total = int(row["total"] or 0)
    accepted = int(row["accepted"] or 0)
    return {
        "total": total,
        "accepted": accepted,
        "quarantined": int(row["quarantined"] or 0),
        "duplicates": int(row["duplicates"] or 0),
        "failed": int(row["failed"] or 0),
        "rows": int(row["rows"] or 0),
        "rows_accepted": int(row["rows_accepted"] or 0),
        "rows_invalid": int(row["rows_invalid"] or 0),
        "success_rate": round(accepted / total * 100, 1) if total else 0.0,
    }


def top_error_fields(path, limit=6) -> list[dict[str, Any]]:
    """Which fields break files most often, counting each file once per field."""
    with connect(path) as conn:
        rows = conn.execute(
            """SELECT COALESCE(field_name, error_code) AS field,
                      COUNT(*) AS errors,
                      COUNT(DISTINCT file_id) AS files
               FROM errors
               WHERE error_code NOT IN ('duplicate_file')
               GROUP BY field
               ORDER BY errors DESC
               LIMIT ?""",
            (limit,),
        ).fetchall()
    return [dict(row) for row in rows]


def clear(path) -> None:
    with connect(path) as conn:
        conn.execute("DELETE FROM errors")
        conn.execute("DELETE FROM files")
        conn.execute("DELETE FROM sqlite_sequence WHERE name IN ('errors','files')")
