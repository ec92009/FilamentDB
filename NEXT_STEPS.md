# Next Steps

Current work is tracked in [YouTrack](https://byelie.youtrack.cloud/issues/FILAMENTDB).

## Availability note reconciled — 2026-09-12

The original request was: “Add a way to mark a filament unavailable when we run
out.” That workflow already exists in the current source:

- The CLI supports `mark-unavailable` and `mark-available` for one or more record
  IDs. Both use `set_filament_availability()` and save changed availability.
- The GUI provides **Mark Unavailable** and **Mark Available** for selected rows,
  persists through the same helper, updates the edit checkbox and refreshes the
  table. The edit form also exposes availability.
- README documents both interfaces. Running out of a filament does not require
  deleting its record.

[FILAMENTDB-7](https://byelie.youtrack.cloud/issue/FILAMENTDB-7) records this
source/document reconciliation. No additional availability requirement was
identified in the original note; this is not fresh installed-app or hardware QA.
If a distinct workflow is requested later, define its missing behavior and
acceptance criteria in YouTrack before implementation.

The demand-before-features gate in
[FILAMENTDB-11](https://byelie.youtrack.cloud/issue/FILAMENTDB-11) remains in force.
This correction does not activate the importer, merge or standalone roadmap.
