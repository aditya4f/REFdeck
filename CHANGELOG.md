# Changelog

All notable changes to REFdeck are documented here. The format follows
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/) and the project uses
[Semantic Versioning](https://semver.org/).

## [Unreleased]

## [0.1.2] - 2026-12-21

### Fixed

- `python -m refdeck.commands_config`, which `rdinit` uses to install the
  commands, now prints a one-line `error:` message instead of a Python
  traceback when the bin directory cannot be written or `commands.toml` is
  invalid. The exit code is unchanged. An unreadable repository
  `commands.toml` is now reported as a configuration error, like the user and
  `REFDECK_COMMANDS_FILE` files already were, so help text falls back to the
  default command names instead of crashing.

### Changed

- Internal cleanup with no change to commands, settings or the web API:
  removed unused code, and merged duplicated helpers (Windows reserved names,
  configured command names, Markdown reference links, server notification
  hooks) into one place each.

## [0.1.1] - 2026-12-19

### Fixed

- Uploaded references are now listed by coding-agent `@` file autocomplete.
  The `refds/` entry in `.gitignore` also hid them from the ripgrep-style file
  search agents use. On startup (and from **Sync .gitignore**) REFdeck now also
  adds rules to the project's `.ignore` that re-include `refds/` for those tools
  while Git keeps ignoring it. Verified with Claude Code, Codex CLI and opencode.
  `refdeck doctor` gains an `agent search` check. Turning `auto_gitignore` off
  leaves both files untouched.

### Security

- `settings.json` is now written with owner-only permissions (`0600`) through
  an exclusively created temporary file that is never opened through a symlink,
  matching how session records were already written. Existing settings files
  are tightened on the next save.

### Documentation

- Added `CONTRIBUTING.md`, `SECURITY.md` (private vulnerability reporting),
  this changelog, and GitHub issue/pull request templates.
- README: CI-verified platform status, accurate project structure, and links
  to the contributor and security guides.

### Development

- The test suite now runs from a fresh clone with a plain `python -m pytest`;
  `tests/test_rdinit.py` bootstraps `rdinit`'s environment itself.
- Added a `ruff` lint job (correctness rules) to CI and fixed its findings in
  the tests.
- `.gitignore` no longer hides future source folders named `lib`, `env`,
  `var`, `downloads`, etc. anywhere in the tree.
- Dependabot keeps the SHA-pinned GitHub Actions up to date.

## [0.1.0] - 2026-12-14

First release on PyPI: `pip install refdeck`.

### Added

- Local upload server (`refdeck`) bound to `127.0.0.1` with per-session token
  authentication, Host/Origin/Fetch Metadata checks and a strict
  Content-Security-Policy.
- Mobile-first web UI for uploading screenshots, images (PNG, JPEG, WEBP, GIF,
  BMP, SVG), PDFs, text/Markdown files and ZIP bundles into a project's
  `refds/` folder, with groups, previews, renaming and copy actions.
- Structural file validation, safe ZIP extraction with decompression-bomb
  limits, symlink-safe storage and automatic `.gitignore` handling.
- Commands: `refdeck` (`status`, `open`, `doctor`, `list`, `clip`, `clean`,
  `rename`, `config`, `version`), `rdlist`, `rdclip`, `rdclean`, `rdrename`,
  `rdconfig`, plus `python -m refdeck`.
- Configurable command names via `commands.toml`; persistent settings in the
  user config directory.
- `rdinit` bootstrapper for Termux and other POSIX checkouts.
- Support for Linux, macOS, Windows and Android/Termux on Python 3.10–3.14,
  with no required runtime dependencies (optional `pillow` extra).

[Unreleased]: https://github.com/aditya4f/REFdeck/compare/v0.1.2...HEAD
[0.1.2]: https://github.com/aditya4f/REFdeck/compare/v0.1.1...v0.1.2
[0.1.1]: https://github.com/aditya4f/REFdeck/compare/v0.1.0...v0.1.1
[0.1.0]: https://github.com/aditya4f/REFdeck/releases/tag/v0.1.0
