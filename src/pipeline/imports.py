"""
Manual import inbox.

Exported listing files are dropped into one folder per website:

    data/imports/<source>/<any name>.json
    data/imports/<source>/<any name>.csv

The folder name is the source label. It is part of the deduplication
key (source, listing id), so the same listing in a later export of the
same website updates the existing row instead of creating a duplicate.

After a file is ingested successfully it is moved to
data/imports/<source>/processed/, so an older export is never read
again (re-reading it could revert a newer price).
"""

import re
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

from collectors.csv_collector import CSVCollector
from collectors.json_collector import JSONCollector
from pipeline.ingestion import SourceConfig


COLLECTORS = {
    ".json": JSONCollector,
    ".csv": CSVCollector
}

PROCESSED_DIR_NAME = "processed"

SOURCE_LABEL_PATTERN = re.compile(r"^[a-z0-9][a-z0-9_-]{0,49}$")


@dataclass(frozen=True)
class DiscoveryResult:
    sources: list
    warnings: list


def _sort_key(path):
    # Oldest export first, so the newest price is applied last.
    return (path.stat().st_mtime, path.name)


def discover_import_sources(imports_dir):
    """
    Return the import files waiting in imports_dir as SourceConfigs.

    A missing imports_dir means there is nothing to import.
    Files that cannot be imported are skipped with a warning.
    """

    imports_dir = Path(imports_dir)
    sources = []
    warnings = []

    if not imports_dir.is_dir():
        return DiscoveryResult(sources, warnings)

    for entry in sorted(imports_dir.iterdir()):

        if entry.is_file():
            if entry.suffix.lower() in COLLECTORS:
                warnings.append(
                    f"{entry.name}: skipped, files must be inside a "
                    f"folder named after the website "
                    f"(e.g. imports/sahibinden/{entry.name})."
                )
            continue

        if not entry.is_dir():
            continue

        if not SOURCE_LABEL_PATTERN.match(entry.name):
            warnings.append(
                f"{entry.name}/: skipped, folder names may only contain "
                f"lowercase letters, digits, '_' and '-'."
            )
            continue

        files = [
            path for path in entry.iterdir()
            if path.is_file() and path.suffix.lower() in COLLECTORS
        ]

        for path in sorted(files, key=_sort_key):
            sources.append(SourceConfig(
                entry.name,
                COLLECTORS[path.suffix.lower()],
                path
            ))

    return DiscoveryResult(sources, warnings)


def should_archive(summary):
    """
    Decide whether an ingested file is finished.

    A file stays in the inbox (and is retried next run) when the file
    could not be read, when a record failed to save, or when not a
    single record was valid (usually wrong column names).
    """

    if summary["status"] == "failed":
        return False

    counts = summary["counts"]

    if counts["failed"] > 0:
        return False

    saved = (
        counts["inserted"]
        + counts["price_updated"]
        + counts["unchanged"]
    )

    return saved > 0


def archive_file(path, now=None):
    """
    Move path into the processed folder next to it.

    An existing file with the same name is never overwritten.
    Returns the new path. Raises OSError if the file cannot be moved
    (for example, it is open in another program).
    """

    path = Path(path)
    target_dir = path.parent / PROCESSED_DIR_NAME
    target_dir.mkdir(exist_ok=True)

    target = target_dir / path.name

    if target.exists():
        stamp = (now or datetime.now()).strftime("%Y%m%d-%H%M%S")
        counter = 1

        while True:
            suffix = "" if counter == 1 else f"-{counter}"
            target = target_dir / f"{path.stem}-{stamp}{suffix}{path.suffix}"

            if not target.exists():
                break

            counter += 1

    return path.rename(target)
