from __future__ import annotations

import os
import re
import tomllib
from dataclasses import dataclass
from pathlib import Path

FIELD_TYPES = ("integer", "decimal", "date", "email", "text")


@dataclass(frozen=True)
class FieldRule:
    name: str
    type: str
    required: bool = False
    minimum: float | None = None


@dataclass(frozen=True)
class Pipeline:
    id: str
    name: str
    filename_pattern: str
    duplicate_key: tuple[str, ...]
    fields: tuple[FieldRule, ...]


@dataclass(frozen=True)
class Settings:
    base_dir: Path
    app_name: str
    database_path: Path
    scan_interval_seconds: float
    incoming_dir: Path
    processed_dir: Path
    quarantine_dir: Path
    # Uploads from the website land here first. The folder monitor does not
    # watch it, so the two can never grab the same file.
    staging_dir: Path
    max_upload_mb: int
    pipelines: tuple[Pipeline, ...]


def _resolve(base: Path, value: str) -> Path:
    path = Path(value)
    return path if path.is_absolute() else base / path


def _pipeline(raw: dict) -> Pipeline:
    pipeline_id = str(raw["id"])
    try:
        re.compile(raw["filename_pattern"])
    except re.error as error:
        raise ValueError(f"Pipeline {pipeline_id!r}: filename_pattern is not a valid regex: {error}") from error

    fields = []
    for item in raw.get("fields", []):
        kind = item.get("type", "text")
        if kind not in FIELD_TYPES:
            raise ValueError(f"Pipeline {pipeline_id!r}, field {item.get('name')!r}: type must be one of {', '.join(FIELD_TYPES)}")
        fields.append(
            FieldRule(
                name=str(item["name"]),
                type=kind,
                required=bool(item.get("required", False)),
                minimum=float(item["minimum"]) if "minimum" in item else None,
            )
        )

    names = {field.name for field in fields}
    duplicate_key = tuple(raw.get("duplicate_key", []))
    unknown = [key for key in duplicate_key if key not in names]
    if unknown:
        raise ValueError(f"Pipeline {pipeline_id!r}: duplicate_key uses unknown fields {unknown}")

    return Pipeline(
        id=pipeline_id,
        name=str(raw["name"]),
        filename_pattern=raw["filename_pattern"],
        duplicate_key=duplicate_key,
        fields=tuple(fields),
    )


def load_settings(config_path: str | Path | None = None) -> Settings:
    path = Path(config_path or os.getenv("DATADROP_CONFIG", "config.toml")).resolve()
    if not path.exists():
        raise FileNotFoundError(f"Configuration file not found: {path}")
    with path.open("rb") as handle:
        data = tomllib.load(handle)

    base = path.parent
    app = data.get("app", {})
    monitor = data.get("monitor", {})
    pipelines = tuple(_pipeline(raw) for raw in data.get("pipelines", []))
    ids = [pipeline.id for pipeline in pipelines]
    if len(ids) != len(set(ids)):
        raise ValueError("Pipeline ids must be unique")

    database_path = _resolve(base, app.get("database_path", "data/datadrop.db"))
    settings = Settings(
        base_dir=base,
        app_name=app.get("name", "DataDrop Guardian"),
        database_path=database_path,
        scan_interval_seconds=max(float(monitor.get("scan_interval_seconds", 1)), 0.2),
        incoming_dir=_resolve(base, monitor.get("incoming_dir", "data/incoming")),
        processed_dir=_resolve(base, monitor.get("processed_dir", "data/processed")),
        quarantine_dir=_resolve(base, monitor.get("quarantine_dir", "data/quarantine")),
        staging_dir=_resolve(base, monitor.get("staging_dir", "data/staging")),
        max_upload_mb=max(int(app.get("max_upload_mb", 20)), 1),
        pipelines=pipelines,
    )
    for folder in (settings.incoming_dir, settings.processed_dir, settings.quarantine_dir, settings.staging_dir):
        folder.mkdir(parents=True, exist_ok=True)
    settings.database_path.parent.mkdir(parents=True, exist_ok=True)
    return settings
