<div align="center">

# DataDrop Guardian

**A checkpoint for data files. Every CSV or JSON export that lands in a folder is fingerprinted, checked row by row and either let through or held back with the exact reason.**

[![tests](https://github.com/artyom129/DataDrop-Guardian/actions/workflows/tests.yml/badge.svg)](https://github.com/artyom129/DataDrop-Guardian/actions/workflows/tests.yml)
![Python](https://img.shields.io/badge/python-3.11%20%7C%203.12-3776AB?logo=python&logoColor=white)
![FastAPI](https://img.shields.io/badge/FastAPI-0.116-009688?logo=fastapi&logoColor=white)
![SQLite](https://img.shields.io/badge/SQLite-WAL-003B57?logo=sqlite&logoColor=white)
![pytest](https://img.shields.io/badge/pytest-32%20tests-0A9EDC?logo=pytest&logoColor=white)
![License](https://img.shields.io/badge/license-MIT-lightgrey)

**🌐 Language:** **English** · [Русский](README.ru.md) · [Қазақша](README.kk.md)

![Intake](docs/screenshots/intake.png)

</div>

---

## 📌 Why I built it

Businesses run on exports nobody looks at: the CRM dumps customers every night, a supplier drops a stock file on SFTP, an internal tool writes a JSON. When one of them arrives with a missing column, a broken date or yesterday's file sent twice, nothing crashes. The bad data just flows downstream and someone finds it a week later.

DataDrop Guardian sits at the door. Nothing reaches `processed/` until it has passed, and nothing is thrown away: rejected files go to `quarantine/` with a row-level explanation.

```text
incoming/
   ↓  waits until the copy has finished
SHA-256 fingerprint  →  already accepted?  →  duplicate
   ↓
schema + row checks
   ↓
accepted   →  processed/
rejected   →  quarantine/  (+ every error, row by row)
   ↓
dashboard · SQLite audit trail · Excel report
```

## 🔄 What I changed in this version

I treated it the way an ops person would: copy real exports into the folder, upload from the browser at the same time, pull the plug halfway, and see what survives.

| Area | What I found | What I did |
| --- | --- | --- |
| Arriving files | The monitor grabbed a file the moment it appeared, so a half-copied export was quarantined as broken | A file is picked up only after its size and timestamp stay the same between two scans. Excel lock files and `.part` downloads are skipped |
| Background task | Only `FileNotFoundError` was caught. A locked file on Windows (`PermissionError`) killed the folder watcher for good | Any error is recorded for that file, the watcher keeps going, and the file is retried only once it changes |
| Stuck records | An unexpected error left the record "processing" and the file in `incoming/`, so it was picked up again every second, forever | The record is closed as `error` with the reason, and the loop stops |
| Uploads | Web uploads were written straight into the watched folder, so the watcher and the request could process the same file at once. Same-named files were overwritten. No size limit | Uploads go through a separate staging folder, one file is processed at a time, uploads are capped (20 MB by default) |
| Empty exports | A CSV with a header and no rows was **accepted**: the classic silent failure of a job that ran but returned nothing | It is quarantined as `empty_file` |
| Optional columns | A missing optional column quarantined the whole file | Only required columns have to be present |
| Numbers | `NaN` and `Infinity` passed as valid balances, because every comparison with NaN is false | Only finite numbers count |
| Readable errors | JSON rows were numbered as if they had a CSV header; a duplicate said "Duplicate key: 202"; a cp1251 file said "'utf-8' codec can't decode byte 0xc0" | JSON rows count from 1, duplicates name the first row, encoding errors say how to export UTF-8 from Excel |
| Retry | "Retry" was offered for duplicates, which can only ever be duplicates again | Retry is for quarantined or failed files, and goes through staging |
| Exports | File names and messages starting with `=` became live Excel formulas | Written as text in CSV and Excel |
| Plumbing | `async` handlers doing blocking file and database work, unclosed SQLite connections, `/health` always "ok", Docker listening on 127.0.0.1, a LICENSE file cut off halfway | All fixed |
| Interface | A generic blue dashboard | A customs desk, described below |

### 🎨 Design

The interface takes its look from a customs desk: warm paper, ink, and three colours that always mean the same thing. Green is accepted, red is quarantined, amber is a duplicate.

The intake page leads with one picture: the pile in `incoming/` splitting into channels, each band as thick as the number of files that took that route. Each file gets a stamped verdict and a map of every row it contained, one cell per row, so you see at a glance whether a file has one bad line or a rotten tail. Click a red cell and the page jumps to that row's error.

| A quarantined file | All files, dark theme |
| --- | --- |
| ![File](docs/screenshots/file.png) | ![Files](docs/screenshots/files-dark.png) |

## ✨ What it does

| Area | Details |
| --- | --- |
| Intake | Watches `incoming/`, accepts drag-and-drop uploads in the browser and `POST /api/upload` |
| Pipelines | Picked by file name pattern in `config.toml`; each lists its fields and a business key |
| Checks | Required columns, empty fields, integer, decimal, date, email, minimum values, duplicate rows by key |
| Duplicates | SHA-256 of the whole file against every accepted file |
| Routing | `processed/` or `quarantine/`, original name kept, never overwritten |
| Audit | Every file, its verdict and every error in SQLite; searchable list; CSV and Excel report |
| Demo | Three buttons create a clean export, a messy one and a resend, through the real pipeline |

## 🚀 Quick start

Python 3.11 or newer.

```bash
python -m venv .venv
# Windows: .venv\Scripts\activate
# macOS/Linux: source .venv/bin/activate
pip install -r requirements.txt
python seed_demo.py      # a week of exports, good and bad
python run.py
```

Open http://127.0.0.1:8000. Drop a file onto the page, or copy one into `data/incoming/` and watch it get sorted.

### Docker

```bash
docker compose up --build
```

`./data` is mounted, so `incoming/`, `processed/`, `quarantine/` and the database live on your disk.

## ⚙️ A pipeline

```toml
[[pipelines]]
id = "customer_export"
name = "Customer Export"
filename_pattern = "(?i).*customer.*\\.(csv|json)$"
duplicate_key = ["customer_id"]

[[pipelines.fields]]
name = "balance"
type = "decimal"       # integer, decimal, date, email, text
required = true
minimum = 0
```

A wrong field type, a duplicate key that names an unknown field, a broken regex or two pipelines with the same id stop the service at start with a clear message.

## 🧪 Tests

```bash
pytest -q
```

32 tests: empty exports, NaN and Infinity, optional columns, JSON row numbers, the UTF-8 hint, duplicate rows, a crash in the middle of processing, duplicate-of messages, staging cleanup, a file that is still being copied, temp files, a locked file that must not loop, upload limits, no overwriting, retry rules, HTML and API errors, health, formula-safe exports, config validation and the sorting picture.

<details>
<summary>🐛 Problems found and fixed in this version</summary>

<br>

- **Half-copied files were quarantined.** The monitor processed a file as soon as it appeared in the folder.
- **One locked file stopped all monitoring.** Only `FileNotFoundError` was handled; `PermissionError` from Windows ended the background task.
- **An endless loop on unexpected errors.** The record stayed "processing", the file stayed in `incoming/`, and every scan created another record.
- **Race between the watcher and uploads.** Both could pick up the same file in `incoming/`.
- **Uploads overwrote waiting files** with the same name and had no size limit.
- **Header-only CSVs were accepted.**
- **Missing optional columns quarantined files.**
- **`NaN` and `Infinity` passed number checks.**
- **JSON row numbers were off by one.**
- **Retry was offered for duplicates.**
- **Excel formula injection** through file names and messages.
- **Blocking work in `async` handlers**, **unclosed SQLite connections**, **`/health` that never checked anything**, **an unreachable Docker container** and **a truncated MIT license**.

</details>

## 📂 Project layout

```text
app/
├── main.py        # routes, uploads, demo, health
├── engine.py      # fingerprint → pipeline → checks → routing, one file at a time
├── monitor.py     # folder watcher: waits for finished copies, skips temp files, no retry loops
├── validation.py  # CSV/JSON loading and row checks
├── database.py    # SQLite audit trail and stats
├── exporter.py    # CSV and Excel, formula-safe
├── views.py       # the sorting picture and the row map
├── templates/  static/
config.toml        # folders and pipelines
seed_demo.py       # a week of demo exports
tests/             # pytest
```

## ⚠️ Limits

- CSV and JSON only, UTF-8. Excel workbooks are quarantined with a clear reason.
- The dashboard has no login. Keep it on localhost or behind a VPN or a proxy with auth.
- Duplicate rows are checked within a file. Across files, the check is for byte-identical files.

---

<div align="center">

*Built and maintained by [Koncha Artyom](https://github.com/artyom129). MIT license.*

</div>
