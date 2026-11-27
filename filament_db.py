#!/usr/bin/env python3

from __future__ import annotations

import argparse
import csv
import os
import sqlite3
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Iterable, Optional, TextIO

from td1_adapter import (
    DEFAULT_TIMEOUT_SECONDS,
    Td1CaptureAdapter,
    Td1CaptureError,
    Td1CaptureResult,
    Td1Status,
    detect_td1_device as detect_td1_device,
    read_td1_scan as read_td1_scan,
)
from tsv_safety import (
    BACKUP_SUFFIX,
    DEFAULT_BACKUP_DIR_NAME,
    DEFAULT_MAX_BACKUPS,
    FIELDNAMES,
    TsvValidationError,
    ValidationIssue,
    atomic_write_file,
    backup_dir_for,
    create_backup,
    ensure_hex_color,
    list_backups,
    load_tsv_records,
    normalize_available,
    normalize_td,
    now_timestamp,
    prune_backups,
    restore_backup,
    serialize_record,
    validate_and_normalize_record,
    validate_records,
    write_tsv_records,
)


PROJECT_DIR = Path(__file__).resolve().parent
ENV_PROJECT_DIR = os.environ.get("FILAMENTDB_PROJECT_DIR")
RUNTIME_PROJECT_DIR = Path(ENV_PROJECT_DIR).expanduser().resolve() if ENV_PROJECT_DIR else PROJECT_DIR
DEFAULT_DB_PATH = RUNTIME_PROJECT_DIR / "data" / "filaments.tsv"
LEGACY_DB_PATH = RUNTIME_PROJECT_DIR / "data" / "filaments.db"


KNOWN_FILAMENT_TYPES = ["PLA", "PETG", "TPU", "ABS", "ASA"]


def is_known_filament_type(filament_type: str) -> bool:
    upper = filament_type.upper()
    return any(known in upper for known in KNOWN_FILAMENT_TYPES)


SAMPLE_FILAMENTS = [
    {
        "brand": "SUNLU",
        "type": "PLA Matte",
        "name": "Matte Black",
        "color": "#111111",
        "td": None,
        "source": "sample",
        "notes": "Starter sample row. TD not measured yet.",
    },
    {
        "brand": "SUNLU",
        "type": "PLA Matte",
        "name": "Matte White",
        "color": "#F2F0E9",
        "td": None,
        "source": "sample",
        "notes": "Starter sample row. TD not measured yet.",
    },
    {
        "brand": "SUNLU",
        "type": "PLA Matte",
        "name": "Matte Red",
        "color": "#C62828",
        "td": None,
        "source": "sample",
        "notes": "Starter sample row. TD not measured yet.",
    },
    {
        "brand": "SUNLU",
        "type": "PLA Matte",
        "name": "Matte Blue",
        "color": "#1F4AA8",
        "td": None,
        "source": "sample",
        "notes": "Starter sample row. TD not measured yet.",
    },
    {
        "brand": "SUNLU",
        "type": "PLA Matte",
        "name": "Matte Green",
        "color": "#2E8B57",
        "td": None,
        "source": "sample",
        "notes": "Starter sample row. TD not measured yet.",
    },
    {
        "brand": "SUNLU",
        "type": "Transparent PLA",
        "name": "Transparent Blue",
        "color": "#2D6CDF",
        "td": None,
        "source": "sample",
        "notes": "Starter sample row. TD not measured yet.",
    },
    {
        "brand": "SUNLU",
        "type": "Transparent PLA",
        "name": "Transparent Red",
        "color": "#D83A34",
        "td": None,
        "source": "sample",
        "notes": "Starter sample row. TD not measured yet.",
    },
    {
        "brand": "SUNLU",
        "type": "Transparent PLA",
        "name": "Transparent Green",
        "color": "#2FAF5A",
        "td": None,
        "source": "sample",
        "notes": "Starter sample row. TD not measured yet.",
    },
    {
        "brand": "SUNLU",
        "type": "Transparent PLA",
        "name": "Transparent Yellow",
        "color": "#F2DA3A",
        "td": None,
        "source": "sample",
        "notes": "Starter sample row. TD not measured yet.",
    },
    {
        "brand": "SUNLU",
        "type": "Transparent PLA",
        "name": "Transparent Clear",
        "color": "#F4F7F9",
        "td": None,
        "source": "sample",
        "notes": "Starter sample row. TD not measured yet.",
    },
    {
        "brand": "SUNLU",
        "type": "Transparent PLA",
        "name": "Transparent Purple",
        "color": "#7A52CC",
        "td": None,
        "source": "sample",
        "notes": "Starter sample row. TD not measured yet.",
    },
]


@dataclass
class FilamentStore:
    path: Path
    records: list[dict[str, object]]
    backup_dir: Optional[Path] = None
    max_backups: int = DEFAULT_MAX_BACKUPS
    last_backup_path: Optional[Path] = None

    def save(
        self,
        *,
        reason: str = "save",
        create_backup: bool = True,
        records: Optional[list[dict[str, object]]] = None,
    ) -> Optional[Path]:
        """Validate records, create a timestamped backup on overwrite, and save atomically."""
        candidate = self.records if records is None else records
        ordered, backup_path = write_tsv_records(
            self.path,
            candidate,
            reason=reason,
            create_backup_file=create_backup,
            backup_dir=self.backup_dir,
            max_backups=self.max_backups,
        )
        self.records = ordered
        if backup_path is not None:
            self.last_backup_path = backup_path
        return backup_path

    def close(self) -> None:
        return


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Local TSV filament database using HueForge-style brand/type/name/td/color fields."
    )
    parser.add_argument(
        "--db",
        default=str(DEFAULT_DB_PATH),
        help=f"TSV database path. Default: {DEFAULT_DB_PATH}",
    )

    subparsers = parser.add_subparsers(dest="command", required=True)

    subparsers.add_parser("init", help="Initialize the local filament database.")

    seed_parser = subparsers.add_parser("seed-samples", help="Insert a small starter sample set.")
    seed_parser.add_argument("--replace", action="store_true", help="Clear existing rows before seeding samples.")

    add_parser = subparsers.add_parser("add", help="Add a filament record.")
    add_parser.add_argument("--brand", required=True, help="Brand.")
    add_parser.add_argument("--type", required=True, help="Type, for example PLA Matte.")
    add_parser.add_argument("--name", required=True, help="HueForge-style material name.")
    add_parser.add_argument("--color", required=True, help="Color HEX like #AABBCC.")
    add_parser.add_argument("--td", type=float, default=None, help="Transmission Distance value, if known.")
    add_parser.add_argument("--source", default="manual", help="Source of the record, for example td1, vendor, or sample.")
    add_parser.add_argument("--notes", default="", help="Optional notes.")
    add_parser.add_argument("--unavailable", action="store_true", help="Save this filament as unavailable (out of stock).")

    list_parser = subparsers.add_parser("list", help="List filament records.")
    list_parser.add_argument("--limit", type=int, default=100, help="Maximum number of rows to show.")

    show_parser = subparsers.add_parser("show", help="Show one filament record.")
    show_parser.add_argument("id", type=int, help="Filament record id.")

    delete_parser = subparsers.add_parser("delete", help="Delete one filament record.")
    delete_parser.add_argument("id", type=int, help="Filament record id.")

    mark_unavailable_parser = subparsers.add_parser("mark-unavailable", help="Mark one or more filament records as unavailable.")
    mark_unavailable_parser.add_argument("ids", type=int, nargs="+", help="One or more filament record ids.")

    mark_available_parser = subparsers.add_parser("mark-available", help="Mark one or more filament records as available.")
    mark_available_parser.add_argument("ids", type=int, nargs="+", help="One or more filament record ids.")

    search_parser = subparsers.add_parser("search", help="Search filament records by text.")
    search_parser.add_argument("query", help="Free-text search query.")
    search_parser.add_argument("--limit", type=int, default=50, help="Maximum number of rows to show.")

    export_parser = subparsers.add_parser("export-csv", help="Export all records to CSV.")
    export_parser.add_argument("path", help="Destination CSV path.")

    subparsers.add_parser("validate", help="Validate the TSV library without modifying it.")

    subparsers.add_parser("backups", help="List available timestamped recovery backups.")

    restore_parser = subparsers.add_parser("restore", help="Restore the TSV library from a recovery backup.")
    restore_parser.add_argument(
        "backup",
        nargs="?",
        default=None,
        help="Backup filename inside the backups folder or full path to a backup TSV.",
    )
    restore_parser.add_argument(
        "--latest",
        action="store_true",
        help="Restore the most recent recovery backup for this database.",
    )

    scan_parser = subparsers.add_parser("scan", help="Read one TD1 scan from the connected device and save it.")
    scan_parser.add_argument("--brand", required=True, help="Brand.")
    scan_parser.add_argument("--type", required=True, help="Type, for example PLA+ 2.0.")
    scan_parser.add_argument("--name", required=True, help="HueForge-style material name.")
    scan_parser.add_argument("--source", default="td1", help="Source label for the saved record.")
    scan_parser.add_argument("--notes", default="", help="Optional notes.")
    scan_parser.add_argument("--unavailable", action="store_true", help="Save this filament as unavailable (out of stock).")
    scan_parser.add_argument(
        "--device",
        default=None,
        help="TD1 serial port or recorded output file. Default: auto-detect /dev/cu.usbmodem*.",
    )
    scan_parser.add_argument(
        "--timeout",
        type=float,
        default=DEFAULT_TIMEOUT_SECONDS,
        help=f"Maximum seconds to wait for a TD1 reading. Default: {DEFAULT_TIMEOUT_SECONDS:g}.",
    )
    scan_parser.add_argument(
        "--allow-duplicate", action="store_true", help="Save even if a row already has the same TD and HEX."
    )

    return parser.parse_args()


def normalize_record(raw: dict[str, object]) -> dict[str, object]:
    """Validate and normalize a single filament record dictionary."""
    normalized, issues = validate_and_normalize_record(
        raw,
        row_number=2,
        require_available="available" in raw,
    )
    if issues or normalized is None:
        raise TsvValidationError(issues)
    return normalized


def legacy_db_candidates(tsv_path: Path) -> list[Path]:
    candidates = [tsv_path.with_suffix(".db"), tsv_path.with_suffix(".sqlite3")]
    if tsv_path.resolve().parent == DEFAULT_DB_PATH.resolve().parent:
        candidates.append(LEGACY_DB_PATH)
    ordered: list[Path] = []
    for candidate in candidates:
        if candidate not in ordered:
            ordered.append(candidate)
    return ordered


def import_legacy_sqlite(legacy_path: Path) -> list[dict[str, object]]:
    connection = sqlite3.connect(str(legacy_path))
    connection.row_factory = sqlite3.Row
    try:
        columns = {
            str(row["name"])
            for row in connection.execute("PRAGMA table_info(filaments)")
        }
        has_available = "available" in columns
        select_available = "available," if has_available else "1 AS available,"
        rows = list(
            connection.execute(
                f"""
                SELECT id, brand, filament_type, name, {select_available} color, td, source, notes, created_at, updated_at
                FROM filaments
                ORDER BY id
                """
            )
        )
    finally:
        connection.close()
    return validate_records([dict(row) for row in rows], path=legacy_path, require_available=has_available)


def connect(
    db_path: Path,
    *,
    backup_dir: Optional[Path] = None,
    max_backups: int = DEFAULT_MAX_BACKUPS,
    persist: bool = True,
) -> FilamentStore:
    """Load the library, optionally deferring initialization and migrations."""
    if persist:
        db_path.parent.mkdir(parents=True, exist_ok=True)
    records: list[dict[str, object]] = []
    current_header: Optional[list[str]] = None
    if db_path.exists():
        records, current_header = load_tsv_records(db_path)

    migrated_from_legacy = False
    if not records:
        for legacy_path in legacy_db_candidates(db_path):
            if legacy_path.exists():
                migrated_records = import_legacy_sqlite(legacy_path)
                if migrated_records:
                    records = migrated_records
                    migrated_from_legacy = True
                    break

    store = FilamentStore(
        path=db_path,
        records=records,
        backup_dir=backup_dir,
        max_backups=max_backups,
    )
    if persist:
        if migrated_from_legacy:
            store.save(reason="legacy-import", create_backup=db_path.exists())
        else:
            migrate_schema(store, current_header=current_header)
    return store


def migrate_schema(store: FilamentStore, *, current_header: Optional[list[str]] = None) -> None:
    if not store.path.exists():
        store.save(reason="init", create_backup=False)
        return
    if current_header is None:
        _, current_header = load_tsv_records(store.path)
    if current_header != FIELDNAMES:
        store.save(reason="migration", create_backup=True)


def next_record_id(store: FilamentStore) -> int:
    return 1 + max((int(record["id"]) for record in store.records), default=0)


def add_filament(
    store: FilamentStore,
    *,
    brand: str,
    filament_type: str,
    name: str,
    available: bool,
    color: str,
    td: Optional[float],
    source: str,
    notes: str,
) -> int:
    timestamp = now_timestamp()
    record_id = next_record_id(store)
    candidate_records = [dict(record) for record in store.records]
    candidate_records.append(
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
            "created_at": timestamp,
            "updated_at": timestamp,
        }
    )
    store.save(records=candidate_records, reason="add")
    return record_id


@dataclass(frozen=True)
class Td1ScanDetails:
    """Library metadata entered by the user before starting a TD1 capture."""

    brand: str
    filament_type: str
    name: str
    notes: str
    available: bool
    source: str = "td1"


def save_td1_scan(
    db_path: Path,
    capture: Td1CaptureResult,
    details: Td1ScanDetails,
    *,
    allow_duplicate: bool = False,
) -> tuple[FilamentStore, int]:
    """Reload, check, and save against current disk state, serializing TD1 scan saves."""
    import fcntl

    measurement = capture.measurement
    db_path = db_path.expanduser().resolve()
    db_path.parent.mkdir(parents=True, exist_ok=True)
    # Lock the directory, whose inode stays stable across atomic TSV replacements.
    directory_fd = os.open(db_path.parent, os.O_RDONLY)
    try:
        fcntl.flock(directory_fd, fcntl.LOCK_EX)
        store = connect(db_path, persist=False)
        if not allow_duplicate:
            td = format_td(measurement.td)
            measured_td = round(measurement.td, 2)
            matches = [
                row["id"]
                for row in store.records
                if row["color"] == measurement.color
                and row["td"] is not None
                and round(float(row["td"]), 2) == measured_td
            ]
            if matches:
                ids = ", ".join(f"#{record_id}" for record_id in matches[:3])
                more = f" and {len(matches) - 3} more" if len(matches) > 3 else ""
                raise Td1CaptureError(
                    Td1Status.DUPLICATE_MEASUREMENT,
                    f"TD {td} and HEX {measurement.color} already match {ids}{more} in the library.",
                    device=capture.device,
                )
        record_id = add_filament(
            store,
            brand=details.brand,
            filament_type=details.filament_type,
            name=details.name,
            available=details.available,
            color=measurement.color,
            td=measurement.td,
            source=details.source,
            notes=details.notes,
        )
        return store, record_id
    finally:
        os.close(directory_fd)


def seed_samples(store: FilamentStore, replace: bool) -> int:
    timestamp = now_timestamp()
    candidate_records = [] if replace else [dict(record) for record in store.records]
    next_id = 1 if replace else next_record_id(store)
    for item in SAMPLE_FILAMENTS:
        candidate_records.append(
            {
                "id": next_id,
                "brand": item["brand"],
                "filament_type": item["type"],
                "name": item["name"],
                "available": True,
                "color": item["color"],
                "td": item["td"],
                "source": item["source"],
                "notes": item["notes"],
                "created_at": timestamp,
                "updated_at": timestamp,
            }
        )
        next_id += 1
    store.save(
        records=candidate_records,
        reason="seed-replace" if replace else "seed-samples",
    )
    return len(SAMPLE_FILAMENTS)


def format_td(value: Optional[float]) -> str:
    return "" if value is None else f"{float(value):.2f}"


def list_filaments(store: FilamentStore, *, limit: Optional[int] = None, query: Optional[str] = None) -> list[dict[str, object]]:
    rows = list(store.records)
    if query:
        needle = query.strip().lower()
        rows = [
            row
            for row in rows
            if needle in str(row["brand"]).lower()
            or needle in str(row["filament_type"]).lower()
            or needle in str(row["name"]).lower()
            or needle in ("available" if normalize_available(row.get("available", True)) else "unavailable")
            or needle in str(row["color"]).lower()
            or needle in str(row["source"]).lower()
            or needle in str(row["notes"]).lower()
        ]
    rows.sort(key=lambda row: int(row["id"]), reverse=True)
    if limit is not None:
        rows = rows[:limit]
    return rows


def fetch_distinct_values(store: FilamentStore, column: str) -> list[str]:
    values = {str(record.get(column, "")).strip() for record in store.records}
    return sorted(value for value in values if value)


def print_rows(rows: list[dict[str, object]]) -> None:
    if not rows:
        print("No filament records found.")
        return

    headers = ["id", "brand", "type", "name", "available", "color", "td", "source"]
    print(" | ".join(headers))
    print("-" * 96)
    for row in rows:
        print(
            " | ".join(
                [
                    str(row["id"]),
                    str(row["brand"]),
                    str(row["filament_type"]),
                    str(row["name"]),
                    "yes" if normalize_available(row.get("available", True)) else "no",
                    str(row["color"]),
                    format_td(normalize_td(row["td"])),
                    str(row["source"]),
                ]
            )
        )


def show_row(row: Optional[dict[str, object]]) -> None:
    if row is None:
        print("Record not found.")
        return
    for key in FIELDNAMES:
        value = row.get(key)
        if key == "td":
            value = format_td(normalize_td(value))
        print(f"{key}: {value}")


def export_csv(store: FilamentStore, path: Path) -> int:
    rows = sorted(store.records, key=lambda row: (str(row["brand"]), str(row["filament_type"]), str(row["name"]), int(row["id"])))

    def _write_csv(handle: TextIO) -> None:
        writer = csv.writer(handle)
        writer.writerow(["id", "brand", "type", "name", "available", "color", "td", "source", "notes", "created_at", "updated_at"])
        for row in rows:
            writer.writerow(
                [
                    row["id"],
                    row["brand"],
                    row["filament_type"],
                    row["name"],
                    normalize_available(row.get("available", True)),
                    row["color"],
                    normalize_td(row["td"]),
                    row["source"],
                    row["notes"],
                    row["created_at"],
                    row["updated_at"],
                ]
            )

    atomic_write_file(path, _write_csv)
    return len(rows)


def delete_row(store: FilamentStore, record_id: int) -> bool:
    candidate_records = [dict(record) for record in store.records if int(record["id"]) != record_id]
    if len(candidate_records) == len(store.records):
        return False
    store.save(records=candidate_records, reason="delete")
    return True


def delete_filaments(store: FilamentStore, record_ids: Iterable[int]) -> int:
    id_set = {int(record_id) for record_id in record_ids}
    candidate_records = [dict(record) for record in store.records if int(record["id"]) not in id_set]
    removed = len(store.records) - len(candidate_records)
    if removed:
        store.save(
            records=candidate_records,
            reason="bulk-delete" if removed > 1 else "delete",
        )
    return removed


def update_filament_color(store: FilamentStore, record_id: int, color: str) -> bool:
    candidate_records = [dict(record) for record in store.records]
    for record in candidate_records:
        if int(record["id"]) == record_id:
            record["color"] = color
            record["updated_at"] = now_timestamp()
            store.save(records=candidate_records, reason="edit-color")
            return True
    return False


def update_filament(
    store: FilamentStore,
    *,
    record_id: int,
    brand: str,
    filament_type: str,
    name: str,
    notes: str,
    available: bool,
) -> bool:
    candidate_records = [dict(record) for record in store.records]
    for record in candidate_records:
        if int(record["id"]) == record_id:
            record["brand"] = brand
            record["filament_type"] = filament_type
            record["name"] = name
            record["notes"] = notes
            record["available"] = bool(available)
            record["updated_at"] = now_timestamp()
            store.save(records=candidate_records, reason="edit")
            return True
    return False


def set_filament_availability(store: FilamentStore, record_ids: Iterable[int], *, available: bool) -> int:
    id_set = {int(record_id) for record_id in record_ids}
    candidate_records = [dict(record) for record in store.records]
    updated = 0
    for record in candidate_records:
        if int(record["id"]) in id_set and normalize_available(record.get("available", True)) != available:
            record["available"] = available
            record["updated_at"] = now_timestamp()
            updated += 1
    if updated:
        store.save(
            records=candidate_records,
            reason="bulk-availability" if updated > 1 else "availability",
        )
    return updated


def fetch_filament(store: FilamentStore, record_id: int) -> Optional[dict[str, object]]:
    for record in store.records:
        if int(record["id"]) == record_id:
            return dict(record)
    return None


def _resolve_backup_argument(db_path: Path, backup_arg: Optional[str], use_latest: bool) -> Path:
    if use_latest:
        backups = list_backups(db_path)
        if not backups:
            raise FileNotFoundError(f"No recovery backups found in {backup_dir_for(db_path)}")
        return backups[0]
    if not backup_arg:
        raise ValueError("Provide a backup filename/path or pass --latest.")
    candidate = Path(backup_arg).expanduser()
    if candidate.exists():
        return candidate.resolve()
    in_backup_dir = backup_dir_for(db_path) / backup_arg
    if in_backup_dir.exists():
        return in_backup_dir.resolve()
    raise FileNotFoundError(
        f"Backup '{backup_arg}' not found as a path or inside {backup_dir_for(db_path)}"
    )


def main() -> int:
    args = parse_args()
    db_path = Path(args.db).expanduser().resolve()

    try:
        if args.command == "validate":
            if not db_path.exists():
                print(f"TSV library not found at {db_path}", file=sys.stderr)
                return 1
            records, _ = load_tsv_records(db_path)
            print(f"Valid TSV: {len(records)} filament record(s) in {db_path}")
            return 0

        if args.command == "backups":
            backups = list_backups(db_path)
            bdir = backup_dir_for(db_path)
            if not backups:
                print(f"No recovery backups found in {bdir}")
                return 0
            print(f"Recovery backups in {bdir} (newest first):")
            for entry in backups:
                print(f"  {entry.name} ({entry.stat().st_size} bytes)")
            return 0

        if args.command == "restore":
            backup_path = _resolve_backup_argument(db_path, args.backup, args.latest)
            restored_records, pre_restore_backup = restore_backup(backup_path, db_path)
            print(f"Restored {len(restored_records)} filament record(s) from {backup_path} to {db_path}")
            if pre_restore_backup is not None:
                print(f"Previous file saved to {pre_restore_backup}")
            return 0

        if args.command == "scan":
            device = Path(args.device) if args.device else None
            details = Td1ScanDetails(args.brand, args.type, args.name, args.notes, not args.unavailable, args.source)
            print("Listening for TD1 scan data...", flush=True)
            capture = Td1CaptureAdapter().capture(device, args.timeout)
            _, record_id = save_td1_scan(db_path, capture, details, allow_duplicate=args.allow_duplicate)
            measurement = capture.measurement
            print(f"Captured TD {measurement.td:.2f} and HEX {measurement.color}; added filament #{record_id} to {db_path}")
            return 0

        store = connect(db_path)

        if args.command == "init":
            print(f"Initialized filament database at {db_path}")
            return 0

        if args.command == "seed-samples":
            inserted = seed_samples(store, replace=args.replace)
            print(f"Seeded {inserted} sample filaments into {db_path}")
            return 0

        if args.command == "add":
            record_id = add_filament(
                store,
                brand=args.brand,
                filament_type=args.type,
                name=args.name,
                available=not args.unavailable,
                color=args.color,
                td=args.td,
                source=args.source,
                notes=args.notes,
            )
            print(f"Added filament #{record_id} to {db_path}")
            return 0

        if args.command == "list":
            rows = list_filaments(store, limit=args.limit)
            rows.sort(key=lambda row: (str(row["brand"]), str(row["filament_type"]), str(row["name"]), int(row["id"])))
            print_rows(rows)
            return 0

        if args.command == "show":
            show_row(fetch_filament(store, args.id))
            return 0

        if args.command == "delete":
            deleted = delete_row(store, args.id)
            if deleted:
                print(f"Deleted filament #{args.id}")
                return 0
            print("Record not found.")
            return 1

        if args.command == "mark-unavailable":
            updated = set_filament_availability(store, args.ids, available=False)
            if updated:
                print(f"Marked {updated} filament(s) unavailable.")
                return 0
            print("No records were updated.")
            return 1

        if args.command == "mark-available":
            updated = set_filament_availability(store, args.ids, available=True)
            if updated:
                print(f"Marked {updated} filament(s) available.")
                return 0
            print("No records were updated.")
            return 1

        if args.command == "search":
            rows = list_filaments(store, limit=args.limit, query=args.query)
            rows.sort(key=lambda row: (str(row["brand"]), str(row["filament_type"]), str(row["name"]), int(row["id"])))
            print_rows(rows)
            return 0

        if args.command == "export-csv":
            path = Path(args.path).expanduser().resolve()
            row_count = export_csv(store, path)
            print(f"Exported {row_count} filaments to {path}")
            return 0

        print(f"Unknown command: {args.command}", file=sys.stderr)
        return 1
    except Td1CaptureError as exc:
        print(f"TD1 error [{exc.status.value}]: {exc.user_message}", file=sys.stderr)
        if exc.status is Td1Status.DUPLICATE_MEASUREMENT:
            print("Use --allow-duplicate with a new scan to save a matching reading intentionally.", file=sys.stderr)
        return 1
    except (TsvValidationError, ValueError, OSError) as exc:
        print(str(exc), file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
