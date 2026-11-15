from app.validation import Loaded, validate

COLUMNS = ["customer_id", "name", "email", "balance", "signup_date"]


def csv_rows(rows, columns=COLUMNS):
    return Loaded("csv", rows, columns, 2)


def test_valid_row(settings):
    pipeline = settings.pipelines[0]
    valid, errors, dupes = validate(
        csv_rows([{"customer_id": "1", "name": "A", "email": "a@b.com", "balance": "10", "signup_date": "2026-08-01"}]),
        pipeline,
    )
    assert len(valid) == 1 and errors == [] and dupes == 0


def test_invalid_and_duplicate(settings):
    pipeline = settings.pipelines[0]
    rows = [
        {"customer_id": "1", "name": "", "email": "bad", "balance": "-1", "signup_date": "x"},
        {"customer_id": "1", "name": "A", "email": "a@b.com", "balance": "2", "signup_date": "2026-08-01"},
    ]
    valid, errors, dupes = validate(csv_rows(rows), pipeline)
    codes = {error["error_code"] for error in errors}
    assert {"required", "invalid_type", "below_minimum", "duplicate_row"} <= codes
    assert dupes == 1 and valid == []


def test_missing_column(settings):
    valid, errors, dupes = validate(csv_rows([{"customer_id": "1"}], ["customer_id"]), settings.pipelines[0])
    assert valid == [] and any(error["error_code"] == "missing_column" for error in errors)
