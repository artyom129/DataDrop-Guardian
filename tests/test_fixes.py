import io
import zipfile
from dataclasses import replace

import pytest
from fastapi.testclient import TestClient

from app import engine as engine_module
from app.config import load_settings
from app.database import get_file, list_files
from app.engine import Engine
from app.exporter import csv_bytes, xlsx_bytes
from app.main import create_app
from app.monitor import FolderMonitor
from app.validation import ParseError, load_records, validate
from app import views

HEADER = "customer_id,name,email,balance,signup_date\n"
GOOD = HEADER + "1,Alice,alice@example.com,10,2026-08-01\n"


# ---------- validation ----------

def test_header_without_rows_is_not_accepted(settings, tmp_path):
    path = tmp_path / "customer_empty.csv"
    path.write_text(HEADER, encoding="utf-8")
    valid, errors, _ = validate(load_records(path), settings.pipelines[0])
    assert [error["error_code"] for error in errors] == ["empty_file"]


@pytest.mark.parametrize("value", ["nan", "NaN", "inf", "-Infinity"])
def test_nan_and_infinity_are_not_numbers(settings, tmp_path, value):
    path = tmp_path / "customer_nan.csv"
    path.write_text(HEADER + f"1,Alice,alice@example.com,{value},2026-08-01\n", encoding="utf-8")
    valid, errors, _ = validate(load_records(path), settings.pipelines[0])
    assert valid == [] and errors[0]["error_code"] == "invalid_type"


def test_missing_optional_column_is_fine(settings, tmp_path):
    pipeline = settings.pipelines[0]
    optional = replace(pipeline, fields=tuple(replace(field, required=field.name != "signup_date") for field in pipeline.fields))
    path = tmp_path / "customer_short.csv"
    path.write_text("customer_id,name,email,balance\n1,Alice,alice@example.com,10\n", encoding="utf-8")
    valid, errors, _ = validate(load_records(path), optional)
    assert errors == [] and len(valid) == 1


def test_json_rows_are_numbered_from_one(settings, tmp_path):
    path = tmp_path / "customer.json"
    path.write_text('[{"customer_id": 1, "name": "", "email": "a@b.co", "balance": 1, "signup_date": "2026-08-01"}]', encoding="utf-8")
    _, errors, _ = validate(load_records(path), settings.pipelines[0])
    assert errors[0]["row_number"] == 1


def test_non_utf8_file_gets_a_helpful_message(tmp_path):
    path = tmp_path / "customer_excel.csv"
    path.write_bytes((HEADER + "1,Айгуль,a@b.co,1,2026-08-01\n").encode("cp1251"))
    with pytest.raises(ParseError, match="UTF-8"):
        load_records(path)


def test_duplicate_row_points_at_the_first_one(settings, tmp_path):
    path = tmp_path / "customer_dupe.csv"
    path.write_text(HEADER + "7,A,a@b.co,1,2026-08-01\n7,B,b@b.co,1,2026-08-01\n", encoding="utf-8")
    _, errors, dupes = validate(load_records(path), settings.pipelines[0])
    assert dupes == 1 and "row 2" in errors[0]["message"]


# ---------- engine ----------

def test_unexpected_failure_marks_the_file_instead_of_leaving_it_processing(settings, monkeypatch):
    path = settings.incoming_dir / "customer_boom.csv"
    path.write_text(GOOD, encoding="utf-8")

    def explode(_):
        raise RuntimeError("disk on fire")

    monkeypatch.setattr(engine_module, "load_records", explode)
    with pytest.raises(RuntimeError):
        Engine(settings).process(path)
    row = list_files(settings.database_path)[0]
    assert row["status"] == "error" and "disk on fire" in row["message"]


def test_duplicate_names_the_original(settings):
    engine = Engine(settings)
    first = engine.process(engine.stage("customer_a.csv", GOOD.encode()))
    second = engine.process(engine.stage("customer_b.csv", GOOD.encode()))
    assert second["status"] == "duplicate"
    assert f"#{first['file_id']}" in second["message"]


def test_staging_folders_are_cleaned_up(settings):
    engine = Engine(settings)
    engine.process(engine.stage("customer_a.csv", GOOD.encode()))
    assert list(settings.staging_dir.iterdir()) == []


# ---------- folder monitor ----------

def test_file_is_picked_up_only_once_it_stops_changing(settings):
    monitor = FolderMonitor(Engine(settings))
    path = settings.incoming_dir / "customer_slow.csv"
    path.write_text(HEADER, encoding="utf-8")
    assert monitor.tick() == 0  # first sighting
    with path.open("a", encoding="utf-8") as handle:
        handle.write("1,Alice,alice@example.com,10,2026-08-01\n")
    assert monitor.tick() == 0  # it grew, still arriving
    assert monitor.tick() == 1
    assert list_files(settings.database_path)[0]["status"] == "accepted"


def test_temp_files_are_ignored(settings):
    monitor = FolderMonitor(Engine(settings))
    for name in ("~$customer.csv", "customer.csv.part", ".customer.csv", "customer.csv.crdownload"):
        (settings.incoming_dir / name).write_text(GOOD, encoding="utf-8")
    monitor.tick()
    assert monitor.tick() == 0
    assert list_files(settings.database_path) == []


def test_a_failing_file_is_not_retried_in_a_loop(settings, monkeypatch):
    engine = Engine(settings)
    monitor = FolderMonitor(engine)
    path = settings.incoming_dir / "customer_locked.csv"
    path.write_text(GOOD, encoding="utf-8")
    calls = []

    def locked(target):
        calls.append(target)
        raise PermissionError("file is locked by another process")

    monkeypatch.setattr(engine, "process", locked)
    monitor.tick()
    monitor.tick()
    monitor.tick()
    monitor.tick()
    assert len(calls) == 1
    assert "locked" in monitor.status.failed["customer_locked.csv"]


# ---------- API ----------

@pytest.fixture
def client(settings):
    with TestClient(create_app(settings_override=replace(settings, max_upload_mb=1))) as test_client:
        yield test_client


def test_upload_limits(client):
    big = b"x" * (1024 * 1024 + 10)
    assert client.post("/api/upload", files={"file": ("customer_big.csv", big)}).status_code == 413
    assert client.post("/api/upload", files={"file": ("customer_empty.csv", b"")}).status_code == 400


def test_upload_does_not_overwrite_a_waiting_file(client, settings):
    waiting = settings.incoming_dir / "customer_same.csv"
    waiting.write_text(GOOD, encoding="utf-8")
    client.post("/api/upload", files={"file": ("customer_same.csv", b"other content")})
    assert waiting.read_text(encoding="utf-8") == GOOD


def test_retry_rules(client):
    duplicate = client.post("/api/demo/duplicate").json()
    assert duplicate["status"] == "duplicate"
    assert client.post(f"/files/{duplicate['file_id']}/retry").status_code == 409

    bad = client.post("/api/demo/invalid").json()
    retried = client.post(f"/files/{bad['file_id']}/retry", follow_redirects=False)
    assert retried.status_code == 303


def test_pages_render(client):
    client.post("/api/demo/invalid")
    for path in ("/", "/files", "/files/1"):
        assert client.get(path).status_code == 200, path
    page = client.get("/files/999")
    assert page.status_code == 404 and "Nothing here" in page.text
    assert client.get("/api/files/999").json() == {"detail": "File not found"}
    assert client.get("/api/files", params={"status": "nope"}).status_code == 422


def test_health_checks_the_database(client):
    body = client.get("/health").json()
    assert body["database"] == "ok" and "waiting_files" in body


# ---------- exports, config, views ----------

def test_exports_keep_formulas_as_text():
    rows = [{"id": 1, "filename": "=HYPERLINK(\"http://x\")", "status": "quarantined", "row_count": 3, "message": "@SUM(A1)"}]
    assert "'=HYPERLINK" in csv_bytes(rows).decode("utf-8-sig")
    with zipfile.ZipFile(io.BytesIO(xlsx_bytes(rows))) as archive:
        assert "<f>" not in archive.read("xl/worksheets/sheet1.xml").decode()


def test_config_rejects_bad_types_and_keys(tmp_path):
    config = tmp_path / "config.toml"
    config.write_text('[[pipelines]]\nid="a"\nname="A"\nfilename_pattern="a"\n[[pipelines.fields]]\nname="x"\ntype="money"\n', encoding="utf-8")
    with pytest.raises(ValueError, match="type"):
        load_settings(config)
    config.write_text('[[pipelines]]\nid="a"\nname="A"\nfilename_pattern="a"\nduplicate_key=["id"]\n[[pipelines.fields]]\nname="x"\n', encoding="utf-8")
    with pytest.raises(ValueError, match="duplicate_key"):
        load_settings(config)


def test_flow_and_row_map():
    picture = views.flow({"total": 4, "accepted": 3, "quarantined": 1, "duplicates": 0, "failed": 0})
    assert [band["count"] for band in picture["bands"]] == [3, 1, 0]
    item = {"row_count": 3, "file_format": "csv", "errors": [
        {"row_number": 3, "error_code": "duplicate_row"},
        {"row_number": 4, "error_code": "required"},
    ]}
    assert [cell["state"] for cell in views.row_map(item)["cells"]] == ["ok", "dup", "bad"]
