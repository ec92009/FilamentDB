Before starting work, also read parent instruction file `~/Dev/AGENTS.md` if it exists, then apply this repo file last.

# AGENTS.md

Working preferences for `~/Dev/FilamentDB`.

## Versioning

- Follow `~/Dev/.SOPs/VERSIONING_SOP.md`.

## Workflow

- Refresh `README.md` and `PRD.md` as part of every commit when the work changes behavior, product direction, workflow, or user-facing expectations.
- Keep `README.md` and `PRD.md` written from an outsider's point of view:
  - explain what FilamentDB is, what it does, and where it is going
  - avoid assuming the reader already knows the project history or internal shorthand

- Replay TD1 fixtures and use temporary TSV paths when testing capture without hardware. For a staged app candidate, build in an isolated worktree so the installed launcher continues to use its current checkout.

## End-of-Cycle Checklist

Run these steps **in order** at the end of every development cycle:

1. **Build the app** — `python build_macos_app.py` (or `bash build_filamentdb_app.sh`)
2. **Dock the app** — add/replace FilamentDB in the macOS Dock from the freshly built bundle
3. **Update docs** — refresh `README.md`, `PRD.md`, and `AGENTS.md` to reflect any changes
4. **Apply versioning if required** — follow `~/Dev/.SOPs/VERSIONING_SOP.md` for versioned releases
5. **Commit** — small, clear commit message
6. **Push** — push to remote so work can be resumed from another machine
7. **Restart the app** — kill any running FilamentDB instance, then open the freshly built `.app`
8. **Optional shortcut** — run `./ship` only if it still matches the canonical versioning policy and current release workflow
