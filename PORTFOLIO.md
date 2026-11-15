# DataDrop Guardian

A local checkpoint for data files: watches an intake folder, fingerprints and validates every CSV or JSON export row by row, and routes it to `processed/` or `quarantine/` with an audit trail.

## What I built

- A folder watcher that waits for copies to finish, skips temp and lock files and never loops on a broken file
- One-at-a-time processing shared by the watcher and web uploads, with uploads isolated in a staging folder
- Schema and row checks (required columns, types, finite numbers, minimums, duplicate business keys) with readable, row-numbered errors
- SHA-256 duplicate detection that names the original file
- A customs-desk interface: a sorting picture of how files were routed, a stamped verdict and a row map for every file
- Formula-safe CSV and Excel audit reports, a REST API, Docker with a health check

## Engineering highlights

Failure handling that closes every record with a reason, staged uploads to avoid races, empty-export detection, 32 pytest tests and CI on Python 3.11 and 3.12.

## Stack

Python, FastAPI, SQLite (WAL), Jinja2, XlsxWriter, pytest, Docker, GitHub Actions.

## Author

Koncha Artyom. Personal project, no client data.
