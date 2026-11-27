"""Atomic TSV persistence, strict row/field validation, and backup recovery helpers."""

from __future__ import annotations

import csv
import math
import os
import re
import stat
import tempfile
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable, Optional, Sequence, TextIO


FIELDNAMES = [
    "id",
    "brand",
    "filament_type",
    "name",
    "available",
    "color",
    "td",
    "source",
    "notes",
    "created_at",
    "updated_at",
]
FIELDNAME_SET = set(FIELDNAMES)
REQUIRED_HEADER_FIELDS = ("id", "brand", "filament_type", "name", "color")

DEFAULT_BACKUP_DIR_NAME = "backups"
DEFAULT_MAX_BACKUPS = 20
BACKUP_SUFFIX = ".bak.tsv"

_TRUTHY_AVAILABLE = {"1", "true", "yes", "y", "available", "in_stock", "instock"}
_FALSY_AVAILABLE = {"0", "false", "no", "n", "unavailable", "out"}
_DISALLOWED_TSV_CHARS = ("\t", "\r", "\n")


@dataclass(frozen=True)
class ValidationIssue:
    """One specific validation error located by 1-based TSV row number and field name."""

    row_number: int
    field: str
    message: str
    value: Optional[str] = None

    def format(self) -> str:
        return f"Row {self.row_number}, field '{self.field}': {self.message}"


class TsvValidationError(ValueError):
    """Raised when a TSV file or record batch fails schema or field validation."""

    def __init__(self, issues: Sequence[ValidationIssue], *, path: Optional[Path] = None) -> None:
        self.issues: tuple[ValidationIssue, ...] = tuple(issues)
        self.path = path
        location = f" for {path}" if path is not None else ""
        header = f"TSV validation failed{location} ({len(self.issues)} issue(s)):"
        details = "\n".join(f"  - {issue.format()}" for issue in self.issues)
        super().__init__(f"{header}\n{details}")


def now_timestamp() -> str:
    """Return the current UTC timestamp formatted to whole seconds."""
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


def ensure_hex_color(value: str) -> str:
    """Normalize and validate a 6-digit hexadecimal color string as #RRGGBB."""
    if not isinstance(value, str):
        raise ValueError(f"Invalid HEX color: {value!r} (expected #RRGGBB)")
    cleaned = value.strip().upper()
    if not cleaned:
        raise ValueError("Invalid HEX color: value is empty (expected #RRGGBB)")
    if not cleaned.startswith("#"):
        cleaned = f"#{cleaned}"
    if len(cleaned) != 7 or any(char not in "0123456789ABCDEF#" for char in cleaned):
        raise ValueError(f"Invalid HEX color: {value!r} (expected #RRGGBB)")
    return cleaned


def normalize_td(value: object) -> Optional[float]:
    """Parse an optional Transmission Distance value as a finite non-negative float."""
    if value is None:
        return None
    if isinstance(value, bool):
        raise ValueError(f"Invalid TD value: {value!r} (expected a non-negative number or blank)")
    if isinstance(value, str):
        stripped = value.strip()
        if stripped == "":
            return None
        raw_value: object = stripped
    else:
        raw_value = value
    try:
        parsed = float(raw_value)
    except (TypeError, ValueError) as exc:
        raise ValueError(
            f"Invalid TD value: {value!r} (expected a non-negative number or blank)"
        ) from exc
    if not math.isfinite(parsed) or parsed < 0.0:
        raise ValueError(
            f"Invalid TD value: {value!r} (expected a finite non-negative number or blank)"
        )
    return parsed


def normalize_available(value: object, *, allow_blank: bool = True) -> bool:
    """Parse an availability value strictly into a boolean."""
    if isinstance(value, bool):
        return value
    if isinstance(value, int) and value in (0, 1):
        return bool(value)
    if value is None:
        if allow_blank:
            return True
        raise ValueError("Availability is empty (expected 1/0, true/false, yes/no, or available/unavailable)")
    if isinstance(value, str):
        normalized = value.strip().lower()
        if normalized == "":
            if allow_blank:
                return True
            raise ValueError("Availability is empty (expected 1/0, true/false, yes/no, or available/unavailable)")
        if normalized in _TRUTHY_AVAILABLE:
            return True
        if normalized in _FALSY_AVAILABLE:
            return False
    raise ValueError(
        f"Invalid availability value: {value!r} (expected 1/0, true/false, yes/no, or available/unavailable)"
    )


def _parse_record_id(value: object) -> int:
    if isinstance(value, bool) or value is None:
        raise ValueError(f"Invalid id {value!r} (expected a positive integer)")
    if isinstance(value, int):
        parsed = value
    elif isinstance(value, str):
        stripped = value.strip()
        if not stripped:
            raise ValueError("id is empty (expected a positive integer)")
        try:
            parsed = int(stripped)
        except ValueError as exc:
            raise ValueError(f"Invalid id {value!r} (expected a positive integer)") from exc
    else:
        raise ValueError(f"Invalid id {value!r} (expected a positive integer)")
    if parsed < 1:
        raise ValueError(f"Invalid id {parsed} (expected a positive integer >= 1)")
    return parsed


def _validate_text_field(
    value: object,
    *,
    field: str,
    row_number: int,
    required: bool,
    default: str = "",
) -> tuple[str, Optional[ValidationIssue]]:
    if value is None:
        if required:
            return "", ValidationIssue(row_number, field, "required value is empty")
        return default, None
    text = str(value)
    if any(ch in text for ch in _DISALLOWED_TSV_CHARS):
        return "", ValidationIssue(
            row_number,
            field,
            "contains disallowed tab or newline characters",
            value=text,
        )
    stripped = text.strip()
    if not stripped:
        if required:
            return "", ValidationIssue(row_number, field, "required value is empty", value=text)
        return default, None
    return stripped, None


def validate_and_normalize_record(
    raw: dict[str, object],
    *,
    row_number: int,
    require_available: bool = True,
    seen_ids: Optional[dict[int, int]] = None,
) -> tuple[Optional[dict[str, object]], list[ValidationIssue]]:
    """Validate and normalize one filament row, returning all detected field issues."""
    issues: list[ValidationIssue] = []
    if not isinstance(raw, dict):
        return None, [ValidationIssue(row_number, "row", f"expected a mapping record, got {type(raw).__name__}")]

    unknown_keys = sorted(str(key) for key in raw if key not in FIELDNAME_SET)
    if unknown_keys:
        issues.append(
            ValidationIssue(
                row_number,
                ", ".join(unknown_keys),
                f"unexpected field(s) not in TSV schema: {', '.join(unknown_keys)}",
            )
        )

    record_id: Optional[int] = None
    try:
        record_id = _parse_record_id(raw.get("id"))
    except ValueError as exc:
        issues.append(ValidationIssue(row_number, "id", str(exc), value=str(raw.get("id", ""))))
    else:
        if seen_ids is not None:
            first_row = seen_ids.get(record_id)
            if first_row is not None:
                issues.append(
                    ValidationIssue(
                        row_number,
                        "id",
                        f"duplicate id {record_id} (already used on row {first_row})",
                        value=str(record_id),
                    )
                )
            else:
                seen_ids[record_id] = row_number

    brand, brand_issue = _validate_text_field(raw.get("brand"), field="brand", row_number=row_number, required=True)
    if brand_issue:
        issues.append(brand_issue)

    filament_type, type_issue = _validate_text_field(
        raw.get("filament_type"), field="filament_type", row_number=row_number, required=True
    )
    if type_issue:
        issues.append(type_issue)

    name, name_issue = _validate_text_field(raw.get("name"), field="name", row_number=row_number, required=True)
    if name_issue:
        issues.append(name_issue)

    available = True
    if require_available or "available" in raw:
        try:
            available = normalize_available(raw.get("available"), allow_blank=not require_available)
        except ValueError as exc:
            issues.append(ValidationIssue(row_number, "available", str(exc), value=str(raw.get("available", ""))))

    color = ""
    raw_color = raw.get("color")
    if raw_color is None or (isinstance(raw_color, str) and not raw_color.strip()):
        issues.append(ValidationIssue(row_number, "color", "required value is empty (expected #RRGGBB)"))
    else:
        try:
            color = ensure_hex_color(str(raw_color))
        except ValueError as exc:
            issues.append(ValidationIssue(row_number, "color", str(exc), value=str(raw_color)))

    td: Optional[float] = None
    try:
        td = normalize_td(raw.get("td"))
    except ValueError as exc:
        issues.append(ValidationIssue(row_number, "td", str(exc), value=str(raw.get("td", ""))))

    source, source_issue = _validate_text_field(
        raw.get("source"), field="source", row_number=row_number, required=False, default="manual"
    )
    if source_issue:
        issues.append(source_issue)

    notes, notes_issue = _validate_text_field(
        raw.get("notes"), field="notes", row_number=row_number, required=False, default=""
    )
    if notes_issue:
        issues.append(notes_issue)

    default_ts = now_timestamp()
    created_at, created_issue = _validate_text_field(
        raw.get("created_at"), field="created_at", row_number=row_number, required=False, default=default_ts
    )
    if created_issue:
        issues.append(created_issue)

    updated_at, updated_issue = _validate_text_field(
        raw.get("updated_at"), field="updated_at", row_number=row_number, required=False, default=default_ts
    )
    if updated_issue:
        issues.append(updated_issue)

    if issues or record_id is None:
        return None, issues

    return (
        {
            "id": record_id,
            "brand": brand,
            "filament_type": filament_type,
            "name": name,
            "available": available,
            "color": color,
            "td": td,
            "source": source,
            "notes": notes,
            "created_at": created_at,
            "updated_at": updated_at,
        },
        [],
    )


def validate_records(
    records: Sequence[dict[str, object]],
    *,
    path: Optional[Path] = None,
    require_available: bool = True,
) -> list[dict[str, object]]:
    """Validate and normalize an entire sequence of filament records."""
    normalized: list[dict[str, object]] = []
    issues: list[ValidationIssue] = []
    seen_ids: dict[int, int] = {}
    for row_number, raw in enumerate(records, start=2):
        record, row_issues = validate_and_normalize_record(
            raw,
            row_number=row_number,
            require_available=require_available,
            seen_ids=seen_ids,
        )
        if row_issues:
            issues.extend(row_issues)
        elif record is not None:
            normalized.append(record)
    if issues:
        raise TsvValidationError(issues, path=path)
    return normalized


def serialize_record(record: dict[str, object]) -> dict[str, str]:
    """Serialize one normalized filament record into TSV string columns."""
    td_value = record["td"]
    return {
        "id": str(int(record["id"])),
        "brand": str(record["brand"]),
        "filament_type": str(record["filament_type"]),
        "name": str(record["name"]),
        "available": "1" if normalize_available(record.get("available", True)) else "0",
        "color": str(record["color"]),
        "td": "" if td_value is None else f"{float(td_value):.2f}",
        "source": str(record["source"]),
        "notes": str(record["notes"]),
        "created_at": str(record["created_at"]),
        "updated_at": str(record["updated_at"]),
    }


def _validate_header(header: list[str], *, path: Path) -> None:
    issues: list[ValidationIssue] = []
    seen_columns: set[str] = set()
    for col_index, col_name in enumerate(header, start=1):
        if not col_name:
            issues.append(ValidationIssue(1, "header", f"column #{col_index} has an empty header name"))
            continue
        if col_name in seen_columns:
            issues.append(ValidationIssue(1, col_name, f"duplicate header column '{col_name}'"))
            continue
        seen_columns.add(col_name)
        if col_name not in FIELDNAME_SET:
            issues.append(
                ValidationIssue(
                    1,
                    col_name,
                    f"unexpected header column '{col_name}' (allowed: {', '.join(FIELDNAMES)})",
                )
            )
    missing_required = [field for field in REQUIRED_HEADER_FIELDS if field not in seen_columns]
    if missing_required:
        issues.append(
            ValidationIssue(
                1,
                ", ".join(missing_required),
                f"missing required header column(s): {', '.join(missing_required)}",
            )
        )
    if issues:
        raise TsvValidationError(issues, path=path)


def load_tsv_records(path: Path) -> tuple[list[dict[str, object]], list[str]]:
    """Load and strictly validate all records from a TSV file without dropping rows."""
    try:
        raw_text = path.read_text(encoding="utf-8-sig")
    except UnicodeDecodeError as exc:
        raise TsvValidationError(
            [ValidationIssue(1, "encoding", f"file is not valid UTF-8: {exc}")],
            path=path,
        ) from exc

    if not raw_text.strip():
        return [], []

    records: list[dict[str, object]] = []
    issues: list[ValidationIssue] = []
    seen_ids: dict[int, int] = {}

    try:
        with path.open("r", newline="", encoding="utf-8-sig") as handle:
            reader = csv.reader(handle, delimiter="\t")
            header = next(reader, None)
            if not header:
                return [], []
            _validate_header(header, path=path)
            has_available = "available" in header
            expected_cols = len(header)

            for raw_row in reader:
                row_number = reader.line_num
                if not raw_row:
                    issues.append(
                        ValidationIssue(
                            row_number,
                            "row",
                            f"blank line found in TSV (expected {expected_cols} tab-separated columns)",
                        )
                    )
                    continue
                if len(raw_row) < expected_cols:
                    missing_cols = header[len(raw_row) :]
                    issues.append(
                        ValidationIssue(
                            row_number,
                            ", ".join(missing_cols),
                            f"truncated row: expected {expected_cols} columns, found {len(raw_row)} "
                            f"(missing: {', '.join(missing_cols)})",
                        )
                    )
                    continue
                if len(raw_row) > expected_cols:
                    extra_count = len(raw_row) - expected_cols
                    issues.append(
                        ValidationIssue(
                            row_number,
                            "columns",
                            f"too many columns: expected {expected_cols}, found {len(raw_row)} "
                            f"({extra_count} extra column(s) would be dropped)",
                        )
                    )
                    continue

                raw_dict: dict[str, object] = dict(zip(header, raw_row))
                record, row_issues = validate_and_normalize_record(
                    raw_dict,
                    row_number=row_number,
                    require_available=has_available,
                    seen_ids=seen_ids,
                )
                if row_issues:
                    issues.extend(row_issues)
                elif record is not None:
                    records.append(record)
    except csv.Error as exc:
        line_num = reader.line_num if "reader" in locals() and reader.line_num > 0 else 1
        raise TsvValidationError(
            [ValidationIssue(line_num, "row", f"malformed TSV syntax: {exc}")],
            path=path,
        ) from exc

    if issues:
        raise TsvValidationError(issues, path=path)
    return records, header


def _fsync_directory(directory: Path) -> None:
    """Best-effort fsync on a directory so atomic renames are durable on POSIX."""
    try:
        dir_fd = os.open(str(directory), os.O_RDONLY)
    except OSError:
        return
    try:
        os.fsync(dir_fd)
    except OSError:
        pass
    finally:
        os.close(dir_fd)


def atomic_write_file(
    target_path: Path,
    write_fn: Callable[[TextIO], None],
    *,
    encoding: str = "utf-8",
    newline: str = "",
) -> None:
    """Write a text file atomically via same-directory temp file, flush+fsync, and os.replace."""
    target_path.parent.mkdir(parents=True, exist_ok=True)
    existing_mode: Optional[int] = None
    if target_path.exists():
        existing_mode = stat.S_IMODE(target_path.stat().st_mode)

    fd, raw_temp_path = tempfile.mkstemp(
        prefix=f".{target_path.name}.",
        suffix=".tmp",
        dir=str(target_path.parent),
    )
    temp_path = Path(raw_temp_path)
    try:
        with os.fdopen(fd, "w", encoding=encoding, newline=newline) as handle:
            fd = -1
            write_fn(handle)
            handle.flush()
            os.fsync(handle.fileno())
        os.chmod(temp_path, existing_mode if existing_mode is not None else 0o644)
        os.replace(temp_path, target_path)
        _fsync_directory(target_path.parent)
    except BaseException:
        if fd >= 0:
            try:
                os.close(fd)
            except OSError:
                pass
        try:
            temp_path.unlink()
        except OSError:
            pass
        raise


def atomic_write_bytes(target_path: Path, data: bytes) -> None:
    """Write raw bytes atomically via same-directory temp file, flush+fsync, and os.replace."""
    target_path.parent.mkdir(parents=True, exist_ok=True)
    fd, raw_temp_path = tempfile.mkstemp(
        prefix=f".{target_path.name}.",
        suffix=".tmp",
        dir=str(target_path.parent),
    )
    temp_path = Path(raw_temp_path)
    try:
        with os.fdopen(fd, "wb") as handle:
            fd = -1
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
        os.chmod(temp_path, 0o644)
        os.replace(temp_path, target_path)
        _fsync_directory(target_path.parent)
    except BaseException:
        if fd >= 0:
            try:
                os.close(fd)
            except OSError:
                pass
        try:
            temp_path.unlink()
        except OSError:
            pass
        raise


def backup_dir_for(db_path: Path, backup_dir: Optional[Path] = None) -> Path:
    """Return the recovery backups directory for a given TSV database path."""
    return backup_dir if backup_dir is not None else db_path.parent / DEFAULT_BACKUP_DIR_NAME


def _sanitize_reason(reason: str) -> str:
    cleaned = re.sub(r"[^a-z0-9-]+", "-", reason.strip().lower()).strip("-")
    return cleaned or "save"


def list_backups(db_path: Path, *, backup_dir: Optional[Path] = None) -> list[Path]:
    """List timestamped recovery backups for db_path sorted newest-first."""
    directory = backup_dir_for(db_path, backup_dir)
    if not directory.exists():
        return []
    prefix = f"{db_path.stem}."
    candidates = [
        entry
        for entry in directory.iterdir()
        if entry.is_file() and entry.name.startswith(prefix) and entry.name.endswith(BACKUP_SUFFIX)
    ]
    return sorted(candidates, key=lambda item: item.name, reverse=True)


def prune_backups(
    db_path: Path,
    *,
    backup_dir: Optional[Path] = None,
    max_backups: int = DEFAULT_MAX_BACKUPS,
) -> list[Path]:
    """Enforce bounded retention by removing the oldest backups beyond max_backups."""
    if max_backups < 1:
        raise ValueError(f"max_backups must be >= 1, got {max_backups}")
    backups = list_backups(db_path, backup_dir=backup_dir)
    removed: list[Path] = []
    for stale in backups[max_backups:]:
        stale.unlink(missing_ok=True)
        removed.append(stale)
    return removed


def create_backup(
    db_path: Path,
    *,
    reason: str = "save",
    backup_dir: Optional[Path] = None,
    max_backups: int = DEFAULT_MAX_BACKUPS,
) -> Optional[Path]:
    """Create a timestamped, atomically written backup of db_path before overwriting it."""
    if not db_path.exists():
        return None
    if max_backups < 1:
        raise ValueError(f"max_backups must be >= 1, got {max_backups}")
    target_dir = backup_dir_for(db_path, backup_dir)
    target_dir.mkdir(parents=True, exist_ok=True)

    timestamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")
    safe_reason = _sanitize_reason(reason)
    backup_path = target_dir / f"{db_path.stem}.{timestamp}.{safe_reason}{BACKUP_SUFFIX}"
    counter = 1
    while backup_path.exists():
        backup_path = target_dir / f"{db_path.stem}.{timestamp}-{counter:02d}.{safe_reason}{BACKUP_SUFFIX}"
        counter += 1

    raw_bytes = db_path.read_bytes()
    atomic_write_bytes(backup_path, raw_bytes)
    prune_backups(db_path, backup_dir=target_dir, max_backups=max_backups)
    return backup_path


def write_tsv_records(
    target_path: Path,
    records: Sequence[dict[str, object]],
    *,
    reason: str = "save",
    create_backup_file: bool = True,
    backup_dir: Optional[Path] = None,
    max_backups: int = DEFAULT_MAX_BACKUPS,
) -> tuple[list[dict[str, object]], Optional[Path]]:
    """Validate records, create a timestamped backup if overwriting, and atomically write TSV."""
    normalized = validate_records(records, path=target_path, require_available=True)
    ordered = sorted(normalized, key=lambda item: int(item["id"]))
    serialized = [serialize_record(record) for record in ordered]

    backup_path: Optional[Path] = None
    if create_backup_file and target_path.exists():
        backup_path = create_backup(
            target_path,
            reason=reason,
            backup_dir=backup_dir,
            max_backups=max_backups,
        )

    def _write_rows(handle: TextIO) -> None:
        writer = csv.DictWriter(handle, fieldnames=FIELDNAMES, delimiter="\t")
        writer.writeheader()
        for row in serialized:
            writer.writerow(row)

    atomic_write_file(target_path, _write_rows)
    return ordered, backup_path


def restore_backup(
    backup_path: Path,
    target_path: Path,
    *,
    backup_dir: Optional[Path] = None,
    max_backups: int = DEFAULT_MAX_BACKUPS,
) -> tuple[list[dict[str, object]], Optional[Path]]:
    """Validate a backup TSV and atomically restore it over target_path after backing up current state."""
    if not backup_path.exists():
        raise FileNotFoundError(f"Backup file not found: {backup_path}")
    records, _ = load_tsv_records(backup_path)
    return write_tsv_records(
        target_path,
        records,
        reason="pre-restore",
        create_backup_file=True,
        backup_dir=backup_dir,
        max_backups=max_backups,
    )
