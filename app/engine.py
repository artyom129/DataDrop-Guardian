from __future__ import annotations

import hashlib
import logging
import re
import shutil
import threading
from pathlib import Path
from uuid import uuid4

from .config import Pipeline, Settings
from .database import accepted_file_with, add_errors, add_file, finish_file
from .validation import ParseError, load_records, validate

log = logging.getLogger(__name__)


def _file_error(code: str, message: str, raw=None) -> dict:
    return {"row_number": None, "field_name": None, "error_code": code, "message": message, "raw_value": raw}


class Engine:
    def __init__(self, settings: Settings):
        self.settings = settings
        # The folder monitor and web uploads both call process(); one at a time
        # keeps the duplicate check honest.
        self._lock = threading.Lock()

    def match_pipeline(self, filename: str) -> Pipeline | None:
        for pipeline in self.settings.pipelines:
            if re.match(pipeline.filename_pattern, filename):
                return pipeline
        return None

    @staticmethod
    def fingerprint(path: Path) -> str:
        digest = hashlib.sha256()
        with path.open("rb") as handle:
            for chunk in iter(lambda: handle.read(65536), b""):
                digest.update(chunk)
        return digest.hexdigest()

    @staticmethod
    def unique(folder: Path, filename: str) -> Path:
        target = folder / filename
        return target if not target.exists() else folder / f"{target.stem}_{uuid4().hex[:8]}{target.suffix}"

    def move(self, path: Path, folder: Path) -> Path:
        target = self.unique(folder, path.name)
        shutil.move(str(path), str(target))
        return target

    def stage(self, filename: str, content: bytes) -> Path:
        """Put an uploaded file somewhere the folder monitor will not see it."""
        folder = self.settings.staging_dir / uuid4().hex
        folder.mkdir(parents=True)
        path = folder / (Path(filename).name or "upload.bin")
        path.write_bytes(content)
        return path

    def process(self, path: Path) -> dict:
        with self._lock:
            try:
                return self._process(path)
            finally:
                # Staged uploads live in their own folder; drop it once the file has moved on.
                parent = path.parent
                if parent.parent == self.settings.staging_dir and parent.exists() and not any(parent.iterdir()):
                    parent.rmdir()

    def _quarantine(self, path: Path, file_id: int, status: str, error: dict) -> dict:
        target = self.move(path, self.settings.quarantine_dir)
        add_errors(self.settings.database_path, file_id, [error])
        finish_file(
            self.settings.database_path, file_id, status=status, error_count=1, message=error["message"], final_path=str(target)
        )
        return {"file_id": file_id, "status": status, "message": error["message"]}

    def _process(self, path: Path) -> dict:
        db = self.settings.database_path
        fingerprint = self.fingerprint(path)
        pipeline = self.match_pipeline(path.name)
        file_id = add_file(db, path.name, pipeline.id if pipeline else None, fingerprint, str(path))

        try:
            if pipeline is None:
                return self._quarantine(
                    path, file_id, "quarantined", _file_error("no_pipeline", "No pipeline matches this file name", path.name)
                )

            original = accepted_file_with(db, fingerprint)
            if original:
                return self._quarantine(
                    path,
                    file_id,
                    "duplicate",
                    _file_error(
                        "duplicate_file",
                        f"Byte-for-byte copy of file #{original['id']} ({original['filename']}), already accepted",
                        fingerprint,
                    ),
                )

            try:
                loaded = load_records(path)
            except ParseError as error:
                return self._quarantine(path, file_id, "quarantined", _file_error("parse_error", f"Could not read the file: {error}"))

            valid, errors, duplicate_rows = validate(loaded, pipeline)
            invalid_rows = len({error["row_number"] for error in errors if error.get("row_number") is not None})
            status = "quarantined" if errors else "accepted"
            target = self.move(path, self.settings.quarantine_dir if errors else self.settings.processed_dir)
            if not errors:
                message = f"Accepted {len(valid)} rows"
            elif invalid_rows:
                message = f"{invalid_rows} of {len(loaded.records)} rows failed, {len(errors)} errors"
            else:
                message = errors[0]["message"]
            add_errors(db, file_id, errors)
            finish_file(
                db,
                file_id,
                status=status,
                file_format=loaded.file_format,
                row_count=len(loaded.records),
                valid_rows=len(valid),
                invalid_rows=invalid_rows,
                duplicate_rows=duplicate_rows,
                error_count=len(errors),
                message=message,
                final_path=str(target),
            )
            return {
                "file_id": file_id,
                "status": status,
                "message": message,
                "row_count": len(loaded.records),
                "valid_rows": len(valid),
                "invalid_rows": invalid_rows,
                "duplicate_rows": duplicate_rows,
                "error_count": len(errors),
            }
        except Exception as error:
            # Before, an unexpected error left the row "processing" forever and
            # the file in incoming/, where the monitor picked it up again every second.
            log.exception("Processing %s failed", path)
            finish_file(db, file_id, status="error", message=f"Processing failed: {error}", final_path=str(path))
            raise
