# FilamentDB

FilamentDB is a local filament library for people who want a clean, editable record of real 3D printing materials and their measured color data.

It stores filament entries in a Git-friendly TSV file, provides a command-line interface for quick edits and exports, and includes a small desktop GUI for browsing, scanning, and correcting filament records on macOS.

## What FilamentDB Does

- keeps a local catalog of filaments with brand, filament type, color name, hex color, and TD value
- tracks filament availability so out-of-stock spools can be marked unavailable instead of deleted
- stores data in `data/filaments.tsv` so the library stays portable and easy to sync
- writes TSV updates atomically and creates timestamped recovery backups before overwriting existing data
- validates TSV headers and rows with exact row numbers and field names so malformed edits are never silently dropped
- supports direct TD1 capture from macOS serial devices
- lets you review and edit records from either the CLI or the GUI
- exports the library to CSV for use in other tools and workflows
- shows a visible build badge in the desktop app so you can confirm which local version is running
- opens with a compact table layout that favors showing about ten rows before scrolling
- validates filament type entries against known material families (PLA, PETG, TPU, ABS, ASA) and warns before saving unrecognized types

## Where FilamentDB Is Going

FilamentDB is moving toward becoming a practical source of truth for real printable filament libraries: measured where possible, easy to maintain by hand, and straightforward to reuse from other local tools such as color-planning or print-prep apps.

Near-term direction:

- stronger duplicate detection and merge workflows
- easier import paths for existing filament libraries
- better provenance around measured vs. derived values
- continued refinement of the desktop app for day-to-day library maintenance

## Current Scope

- local TSV library with atomic saves, strict row/field validation, and automatic timestamped recovery backups
- command-line CRUD, validation, backup listing, and restore workflow
- desktop GUI for browsing and editing records
- visible top-right build badge in the desktop GUI
- denser default table layout with roughly ten visible rows
- optional starter sample rows
- direct TD1 capture from macOS serial output with validation and duplicate prompts
- filament type sanity check (warns on unrecognized material families; user can modify or bypass)

## Data Model

Each filament row centers on a simple, practical set of fields:

- `brand`
- `type`
- `name`
- `available` (`yes`/`no`)
- `color`
- `td`

Optional support fields:

- `source`
- `notes`

Internally, the stored column name is `filament_type` to avoid `type` awkwardness in the code, but the CLI and exported shape are presented as `type`.

## Getting Started

Initialize the local database:

```bash
cd /path/to/FilamentDB
uv run python filament_db.py init
```

The active library lives in `data/filaments.tsv` inside this repo (or the path you pass with `--db`). If an older `data/filaments.db` exists in the same checkout, FilamentDB will import it automatically the first time the TSV is empty.

After you confirm the TSV contains the expected rows, archive or delete any leftover `filaments.db` files so the TSV becomes the only active source of truth.

## Storage Safety and Recovery

FilamentDB treats the TSV file as your source of truth and protects it against partial writes, malformed manual edits, and accidental overwrites:

- **Active TSV location**: `data/filaments.tsv` by default (or the custom file path passed via `--db`).
- **Atomic writes**: Every save writes to a temporary file in the same directory, flushes and `fsync`s it to disk, and swaps it into place with `os.replace`. If anything fails mid-write, the temporary file is removed and the previous `filaments.tsv` stays intact.
- **Automatic timestamped backups**: Before overwriting an existing TSV (on saves, edits, deletes, bulk availability changes, sample replacement, schema migration, or legacy SQLite import), FilamentDB saves an exact copy of the previous file in a sibling `backups/` folder — `data/backups/` for the default library, which is gitignored so recovery files do not clutter Git history.
- **Backup naming and retention**: Backups use the sortable UTC format `<stem>.<YYYYMMDDTHHMMSSffffffZ>.<reason>.bak.tsv` (for example, `filaments.20261127T101500123456Z.bulk-delete.bak.tsv`). FilamentDB keeps the 20 most recent backups per library and automatically prunes older ones.
- **Strict validation**: On load and before every save, FilamentDB validates the header and every row (`id`, `brand`, `filament_type`, `name`, `available`, `color`, `td`, column counts, and duplicate IDs). If anything is malformed, FilamentDB reports the exact row numbers and field names without silently dropping rows or overwriting a valid file.

### Checking and Recovering the Library

Validate the TSV file without modifying it:

```bash
uv run python filament_db.py validate
```

List available timestamped recovery backups (newest first):

```bash
uv run python filament_db.py backups
```

Restore the most recent backup (or a specific backup filename/path):

```bash
uv run python filament_db.py restore --latest
uv run python filament_db.py restore filaments.20261127T101500123456Z.delete.bak.tsv
```

`restore` validates the chosen backup first, saves a `pre-restore` snapshot of the current file in `data/backups/`, and atomically replaces the active TSV. Both `backups` and `restore` continue to work even if the active `data/filaments.tsv` currently fails validation. You can also recover manually at any time by copying a `.bak.tsv` file from `data/backups/` over `data/filaments.tsv`.

Launch the desktop GUI:

```bash
cd /path/to/FilamentDB
uv run python filament_db_gui.py
```

Build the macOS app bundle:

```bash
cd /path/to/FilamentDB
./build_filamentdb_app.sh
```

That creates `dist/filamentDB.app`.

## Common CLI Commands

Seed a small starter sample set:

```bash
uv run python filament_db.py seed-samples --replace
```

Add a filament manually:

```bash
uv run python filament_db.py add \
  --brand SUNLU \
  --type "PLA Matte" \
  --name "Matte Red" \
  --color "#C62828" \
  --td 5.6 \
  --source td1 \
  --notes "Measured on BIQU TD1"
```

Add one that is already out of stock:

```bash
uv run python filament_db.py add \
  --brand SUNLU \
  --type "PLA Matte" \
  --name "Matte Red (empty spool)" \
  --color "#C62828" \
  --unavailable
```

List all filaments:

```bash
uv run python filament_db.py list
```

Search by free text:

```bash
uv run python filament_db.py search matte
```

Show one record:

```bash
uv run python filament_db.py show 1
```

Delete one record:

```bash
uv run python filament_db.py delete 1
```

Mark filaments unavailable/available:

```bash
uv run python filament_db.py mark-unavailable 12 19
uv run python filament_db.py mark-available 19
```

Export to CSV:

```bash
uv run python filament_db.py export-csv out/filaments.csv
```

Capture one filament directly from the connected TD1:

```bash
uv run python filament_db.py scan \
  --brand SUNLU \
  --type "PLA+ 2.0" \
  --name "Coffee"
```

If needed, point it at a specific serial device:

```bash
uv run python filament_db.py scan \
  --brand SUNLU \
  --type "PLA+ 2.0" \
  --name "Coffee" \
  --device /dev/cu.usbmodem21101
```

### TD1 Troubleshooting

| Scan result | What to do |
| --- | --- |
| **TD1 not found** | Connect or reconnect the device with a USB data cable. If several serial devices are connected, pass the TD1 path with `--device`. |
| **Unreadable TD1 output** | Check the cable and port, close other apps using the TD1, then insert the filament and retry. This also covers a timeout before the device sends a measurement. |
| **Invalid TD1 measurement** | Re-seat the filament and check calibration. A capture needs both a finite TD from 0 to 100 and a six-digit RGB hex color. |
| **Duplicate TD1 measurement** | The captured color and TD, compared to two decimal places, match a library record. Swap or re-seat the filament to rescan, or confirm the added row in the desktop prompt. In the CLI, run a new scan with `--allow-duplicate` to save a matching reading intentionally. |

A declined duplicate or failed capture leaves the library untouched.

## GUI Workflow

The desktop GUI wraps the same library and scan workflow:

- choose or type `brand`
- choose or type `type`
- choose or type `name`
- set `Status` as available or out of stock
- confirm the running build from the version badge in the top-right corner
- press `Scan from TD1` while the filament is in the TD1
- use the saved `TD` and `HEX` after the scan finishes, confirming a new entry if the reading matches an existing record
- review the swatch next to the saved `HEX`
- correct the color by typing a new hex value or double-clicking the swatch
- browse the full table with row swatches, sorting, search, and a denser default row height
- double-click a row to load it back into the editor
- save edits to brand, type, name, notes, status, and color
- use `Mark Unavailable` / `Mark Available` on selected rows when spool stock changes
- delete selected rows when they are no longer needed
- get a warning and the option to modify or bypass if the filament type doesn't match a known material (PLA, PETG, TPU, ABS, ASA)

On macOS, the table follows native natural scrolling behavior instead of a custom inverted scroll model.

## Testing and Release Smoke Checks

FilamentDB includes automated tests and a deterministic release smoke check that run completely offline against isolated temporary files—they never modify your active `data/filaments.tsv` library, touch macOS app bundles or the Dock, or require a connected TD1 device.

Run the full automated test suite (TSV write safety, TD1 serial replay, offscreen PySide6 GUI, and release smoke):

```bash
uv run pytest -v
```

Replay the serial fixtures without hardware with `uv run pytest -q tests/test_td1_adapter.py`. The scan command also accepts a serial output file via `--device`. Use a separate `--db` path for replay so that successful scans land in a temporary library.

Run only the non-interactive offscreen GUI tests for startup, editing, and TD1 scan outcomes:

```bash
QT_QPA_PLATFORM=offscreen uv run pytest -v tests/test_gui_smoke.py
```

Run the deterministic release smoke check before tagging or packaging a build:

```bash
uv run python scripts/release_smoke.py
```

The release smoke command verifies four areas in sequence and exits non-zero if any check fails:

- **Package and version metadata alignment** across `pyproject.toml`, `uv.lock`, `build_macos_app.py`, and the GUI `VISIBLE_VERSION` badge
- **Starter sample data validation and seeding** in an isolated temporary TSV
- **CLI round-trip basics** (`validate`, `add`, `list`, `search`, `show`, `mark-unavailable`, `mark-available`, `export-csv`, `delete`, `backups`, and `restore --latest`) against an isolated temporary copy of the library
- **Offscreen GUI smoke suite** (`tests/test_gui_smoke.py` with `QT_QPA_PLATFORM=offscreen`)

Pass `--json` (`uv run python scripts/release_smoke.py --json`) for machine-readable output.

## Sample Data

The seeded sample rows are intentionally conservative. They exist as starter placeholders, are labeled with `source=sample`, and leave `td` blank until you measure or import trustworthy values.

The current starter set includes:

- `SUNLU PLA Matte`: Black, White, Red, Blue, Green
- `SUNLU Transparent PLA`: Blue, Red, Green, Yellow, Clear, Purple
