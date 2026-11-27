# Product Requirements Document

## Product

FilamentDB

## Summary

FilamentDB is a local-first filament library for tracking real 3D printing materials, especially when measured color and TD data matter. It combines a human-editable TSV data store with a lightweight CLI and desktop GUI so a single user can build and maintain a trustworthy personal filament catalog.

## Problem

Filament information is often scattered across spool labels, slicer presets, handwritten notes, and one-off measurements. That makes it hard to answer basic workflow questions reliably:

- which filament was actually measured
- what TD value belongs to a specific spool or color
- whether a stored color is scanned, estimated, or manually corrected
- which local file should be treated as the current source of truth

FilamentDB exists to replace that mess with one practical, portable library.

## Target User

The primary user is an individual maker maintaining a personal filament collection across one or more local machines.

That user needs to:

- record real filament metadata quickly
- capture TD1 readings when hardware is available
- correct colors by hand when the scan is imperfect
- keep the library easy to inspect, sync, and reuse from other local tools

## Product Goals

- provide one local source of truth for filament records
- keep the storage format easy to edit, diff, and sync
- make measured filament data faster to capture than ad hoc note-taking
- support both scriptable and GUI-driven maintenance
- stay simple enough to use regularly instead of becoming another abandoned database

## Non-Goals

- multi-user cloud sync
- enterprise inventory management
- slicer-profile management for every printer setting
- automatic vendor catalog ingestion at broad marketplace scale

## Core Experience

1. Create or open a local FilamentDB checkout.
2. Initialize the TSV-backed library.
3. Add filaments manually or scan them from a TD1 device.
4. Review the saved row in the GUI table or CLI output.
5. Correct color, notes, or naming as needed.
6. Export or reuse the library from downstream print-planning workflows.

## Current Functional Requirements

- Store filament rows in `data/filaments.tsv` (or a caller-specified `--db` TSV path).
- Persist all TSV writes atomically (same-directory temporary file, flush + `fsync`, and `os.replace`) and clean up temporary files on failure so partial or truncated libraries are never left behind.
- Automatically create timestamped recovery backups in a sibling `backups/` folder (`data/backups/` for the default library, gitignored) before overwriting an existing TSV during saves, edits, deletes, bulk edits, sample resets, migrations, or legacy imports, with bounded retention (20 most recent backups by default).
- Validate TSV headers and rows strictly on load and before every write, reporting exact row numbers and field names for malformed data without silently dropping rows or overwriting a valid library.
- Support CLI commands to validate the active TSV (`validate`), list timestamped recovery backups (`backups`), and safely restore a validated backup (`restore` / `restore --latest`) while preserving a `pre-restore` snapshot of the replaced file.
- Support create, list, search, show, delete, availability toggles, and CSV export operations from the CLI.
- Support seeding a small starter sample set.
- Support TD1 scan capture from macOS serial output, accepting paired display fields or a CSV reading with a finite TD from 0 to 100 and a six-digit RGB hex color.
- Give the CLI and GUI distinct recovery messages for a missing device, unreadable output, or an invalid reading. If TD to two decimal places and HEX match an existing row, require explicit confirmation before saving another entry.
- Replay serial-output fixtures in automated tests and cover failures and duplicate confirmation against isolated TSV files without a connected TD1.
- Support browsing, sorting, searching, editing, availability changes, and deleting rows in the GUI, surfacing validation or write errors clearly without leaving unsaved state out of sync with disk.
- Support manual color correction through typed hex input and swatch-driven editing.
- Show a visible build version badge in the desktop app so the running local build is easy to identify.
- Default the desktop table view to a denser layout that shows about ten rows before scrolling.
- Preserve compatibility with older local SQLite data by importing legacy `filaments.db` into TSV when needed.
- Validate filament type against known material families (PLA, PETG, TPU, ABS, ASA) before saving; if the type is unrecognized, warn the user and let them modify or bypass the check.
- Provide non-interactive offscreen GUI smoke tests and a deterministic release smoke check (`scripts/release_smoke.py`) that verify CLI workflows, starter sample data, version metadata alignment, and core desktop UI flows in isolated temporary storage without touching the active library or requiring TD1 hardware.

## Product Principles

- local-first over cloud-first
- editable plain-text data over opaque storage
- measured values over guessed values when available
- practical daily usability over feature sprawl
- clear provenance over silent assumptions

## Near-Term Roadmap

- duplicate detection beyond TD1 scans and safer merge workflows
- importers for existing personal or vendor datasets
- clearer provenance labels for scanned, derived, imported, and manually corrected values
- continued polish for the desktop editing flow

## Success Criteria

- the user can maintain the full active filament library in one place
- measured TD and color data are easier to capture and revisit than before
- the TSV file remains trustworthy enough to treat as the canonical local dataset
- downstream tools can rely on FilamentDB instead of hard-coded material assumptions
