from __future__ import annotations

import logging
from dataclasses import dataclass, field
from pathlib import Path

from .database import now
from .engine import Engine

log = logging.getLogger(__name__)

# Excel lock files, browser downloads and editors' temp files are not exports.
TEMP_PREFIXES = (".", "~$")
TEMP_SUFFIXES = (".tmp", ".part", ".crdownload", ".partial", ".swp")

Signature = tuple[int, int]  # size, mtime in ns


@dataclass
class MonitorStatus:
    last_scan_at: str | None = None
    waiting: int = 0
    last_error: str | None = None
    processed: int = 0
    failed: dict[str, str] = field(default_factory=dict)


class FolderMonitor:
    """Picks up files from incoming/ once they have stopped changing."""

    def __init__(self, engine: Engine):
        self.engine = engine
        self.folder = engine.settings.incoming_dir
        self.status = MonitorStatus()
        self._last_seen: dict[Path, Signature] = {}
        self._failed: dict[Path, Signature] = {}

    @staticmethod
    def is_temp(path: Path) -> bool:
        name = path.name.lower()
        return name.startswith(TEMP_PREFIXES) or name.endswith(TEMP_SUFFIXES)

    @staticmethod
    def signature(path: Path) -> Signature | None:
        try:
            stat = path.stat()
        except OSError:
            return None
        return stat.st_size, stat.st_mtime_ns

    def ready_files(self) -> list[Path]:
        """Files whose size and mtime are the same as on the previous scan.

        A file still being copied in grows between scans; the old code read it
        half-written and quarantined a perfectly good export.
        """
        current: dict[Path, Signature] = {}
        for path in sorted(self.folder.iterdir()):
            if not path.is_file() or self.is_temp(path):
                continue
            signature = self.signature(path)
            if signature is None or signature[0] == 0:
                continue
            current[path] = signature

        ready = [
            path
            for path, signature in current.items()
            if self._last_seen.get(path) == signature and self._failed.get(path) != signature
        ]
        self._last_seen = current
        self.status.waiting = len(current) - len(ready)
        return ready

    def tick(self) -> int:
        processed = 0
        for path in self.ready_files():
            signature = self.signature(path)
            try:
                self.engine.process(path)
                processed += 1
                self._failed.pop(path, None)
                self.status.failed.pop(path.name, None)
            except FileNotFoundError:
                continue  # moved or deleted while we looked at it
            except Exception as error:
                # A locked file (PermissionError on Windows) or any other surprise
                # used to kill the background task for good. Remember the failure
                # and try again only once the file changes.
                log.exception("Could not process %s", path)
                if signature:
                    self._failed[path] = signature
                self.status.failed[path.name] = str(error)
        self.status.processed += processed
        self.status.last_scan_at = now()
        self.status.last_error = next(iter(self.status.failed.values()), None)
        return processed
