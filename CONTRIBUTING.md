# Contributing to REFdeck

Thanks for your interest in REFdeck! Bug reports, fixes, documentation
improvements, platform testing (especially on real Termux devices, macOS and
Windows) and well-scoped features are all welcome.

REFdeck is a small, security-sensitive tool: it runs a local HTTP server and
writes uploaded files into your projects. Contributions are judged first on
correctness and safety, then on simplicity. Please read this guide before
opening a pull request.

- [Ground rules](#ground-rules)
- [Getting the code](#getting-the-code)
- [Development environment](#development-environment)
- [Running tests and checks](#running-tests-and-checks)
- [Project structure](#project-structure)
- [Coding conventions](#coding-conventions)
- [Reporting bugs and requesting features](#reporting-bugs-and-requesting-features)
- [Pull request workflow](#pull-request-workflow)
- [Commit messages](#commit-messages)
- [Documentation](#documentation)
- [Security vulnerabilities](#security-vulnerabilities)
- [Releases](#releases)
- [License](#license)

## Ground rules

- **No runtime dependencies.** `dependencies = []` in `pyproject.toml` is a
  feature: REFdeck must install with nothing but Python 3.10+ (including on
  Termux, where compiled wheels are often unavailable). Optional extras
  (`pillow`) and test-only tools are fine.
- **Never weaken a security check or a test to make something pass.** If a
  test is wrong, fix the test so it models reality more accurately and explain
  why in the pull request.
- **Keep existing behaviour and CLI compatible.** Command names, flags,
  settings keys, the `refds/` layout and `rdinit` workflows are relied on by
  users and scripts.
- Be respectful and constructive in issues and reviews.

## Getting the code

1. Fork <https://github.com/aditya4f/REFdeck> on GitHub.
2. Clone your fork and add the upstream remote:

   ```bash
   git clone https://github.com/<your-username>/REFdeck.git
   cd REFdeck
   git remote add upstream https://github.com/aditya4f/REFdeck.git
   ```

3. Create a branch for your change from an up-to-date `main`:

   ```bash
   git fetch upstream
   git switch -c fix/short-description upstream/main
   ```

## Development environment

You need **Python 3.10 or newer** and `git`. Install REFdeck in editable mode
with the test dependencies (`pytest` and `Pillow`, via the `dev` extra):

```bash
python3 -m venv .venv
source .venv/bin/activate          # Windows PowerShell: .\.venv\Scripts\Activate.ps1
python -m pip install --upgrade pip
python -m pip install -e ".[dev]"
```

The `refdeck`, `rdlist`, `rdclean`, `rdconfig`, `rdclip` and `rdrename`
commands inside the venv now run your working copy.

**Termux:** Pillow usually has no prebuilt wheel for Android, so use Termux's
package and let the venv see it:

```bash
pkg install python python-pillow git
python -m venv --system-site-packages .venv
source .venv/bin/activate
python -m pip install -e . pytest
```

**`rdinit` (POSIX/Termux):** `./rdinit --install-only` creates its own
`.venv` in the checkout, installs REFdeck in editable mode and links the
commands into `$PREFIX/bin` or `~/.local/bin`. It is the recommended way to
*use* a checkout; for development the explicit venv above is clearer.

**Keep your real settings out of the way.** REFdeck stores settings and
session records in `~/.config/refdeck` (`%APPDATA%\refdeck` on Windows). When
experimenting manually, point it elsewhere:

```bash
export REFDECK_CONFIG_DIR="$PWD/.refdeck_test_config"   # git-ignored
```

The test suite already isolates this automatically.

## Running tests and checks

Run the full suite from the repository root:

```bash
python -m pytest
```

- `tests/test_rdinit.py` exercises the POSIX `rdinit` script. On its first run
  in a fresh clone it bootstraps `rdinit`'s `.venv` once, which takes a minute
  or two and needs network access to fetch the build backend (`flit_core`).
  It needs a POSIX `sh`, so on Windows run
  `python -m pytest --ignore=tests/test_rdinit.py` (CI runs the full suite on
  Linux and macOS, and install/smoke tests on Windows).
- One web UI test additionally runs browser-side checks with `node` when it is
  installed; without `node` that part is skipped.
- `tests/test_agent_discovery.py` checks coding-agent `@` file discovery with
  the real `rg` (ripgrep) binary; those tests are skipped when `rg` is not on
  `PATH`. Install it to run them (`pkg install ripgrep` on Termux,
  `sudo apt-get install ripgrep` on Debian/Ubuntu, `brew install ripgrep` on
  macOS). CI installs it, so they run there.
- Pillow is installed by the `dev` extra; one test requires it.

**Lint** (correctness rules only, configured in `pyproject.toml`):

```bash
python -m pip install ruff        # Termux: pkg install ruff
ruff check .
```

**Packaging** (when you touch `pyproject.toml`, package data or entry points):

```bash
python -m pip install build twine
python -m build
python -m twine check --strict dist/*
```

To smoke-test the built wheel exactly as users get it (isolated config, a real
server and a real image upload):

```bash
python -m venv /tmp/refdeck-wheel
/tmp/refdeck-wheel/bin/python -m pip install dist/refdeck-*.whl
cd /tmp && /tmp/refdeck-wheel/bin/python -I "$OLDPWD/.github/scripts/smoke_installed.py"
```

CI (`.github/workflows/build.yml`) runs all of the above on every push and
pull request: lint, build + metadata/content checks, wheel/sdist installs on
Linux (Python 3.10, 3.12, 3.14) and Windows (3.10, 3.14), and `pytest` on
Linux (3.10, 3.14) and macOS (3.12).

## Project structure

```text
refdeck/
├── cli.py              # `refdeck` entry point, subcommand dispatch, server lifecycle
├── extra_cli.py        # rdlist / rdclean / rdconfig / rdclip handlers
├── rename_cli.py       # rdrename handler
├── commands_config.py  # commands.toml parsing/validation, wrapper (shim) installer
├── config.py           # Defaults, limits, settings.json persistence, RefdeckConfig
├── server.py           # ThreadingHTTPServer routes and error mapping
├── security.py         # Token auth, Host/Origin/Fetch Metadata checks, headers
├── multipart.py        # Streaming multipart/form-data parser
├── uploader.py         # File type detection, structural validation, safe ZIP extraction
├── storage.py          # refds/ layout, groups, atomic commits, .gitignore handling
├── naming.py           # Smart filename classification and sanitisation
├── session.py          # Per-project session records (owner-only files)
├── clipboard.py        # Cross-platform clipboard backends
├── doctor.py           # `refdeck doctor` diagnostics
├── term.py             # Terminal width/colour-aware output
├── __main__.py         # `python -m refdeck`
└── web/                # Static UI (HTML/CSS/JS, no build step)
tests/                  # pytest suite; conftest.py holds shared helpers
rdinit                  # POSIX sh bootstrapper/launcher for checkouts
commands.toml           # Default command names/aliases used by checkouts
.github/workflows/      # CI and release workflows
.github/scripts/        # Smoke test for installed distributions
```

Adding a **subcommand** touches several places: `_SUBCOMMANDS` and dispatch in
`refdeck/cli.py`, the subcommand list in `rdinit`, the CLI reference in
`README.md`, and tests. Adding a standalone **command** (like `rdlist`) also
needs `ACTION_ORDER`/`DEFAULT_COMMANDS` in `refdeck/commands_config.py`,
`commands.toml` and `[project.scripts]` in `pyproject.toml`.

## Coding conventions

- Python 3.10+ standard library only in `refdeck/`. Start modules with
  `from __future__ import annotations`; use type hints, `pathlib.Path` and
  short docstrings, following the surrounding code.
- Filesystem code must stay containment-safe: validate names, never follow
  symlinks out of storage (`O_NOFOLLOW`, `lstat`), create files with
  `O_CREAT | O_EXCL` and owner-only permissions where applicable, write
  atomically (temp file + `os.replace`) and never delete recursively.
- The server must stay bound to `127.0.0.1`, keep token authentication on
  every `/api/*` route and keep the Host/Origin/Fetch Metadata checks.
- Platform differences (Windows, macOS, Termux/Android) belong in small,
  explicit branches with tests that mock the platform where needed; avoid
  behaviour that only works on one OS.
- The web UI is served with a strict Content-Security-Policy
  (`script-src 'self'; style-src 'self'`): no inline scripts, inline event
  handlers or inline styles, and no external resources.
- Every bug fix comes with a test that fails without it. Tests must not touch
  the real user config, home directory or network services; use `tmp_path` and
  the helpers in `tests/conftest.py` (for example `make_test_client` for a live
  server, `running_server_process` for a separate live process).
- `ruff check .` must pass.

## Reporting bugs and requesting features

Use [GitHub Issues](https://github.com/aditya4f/REFdeck/issues) and pick the
bug report or feature request template. For bugs, include:

- the output of `refdeck version -v` and `refdeck doctor`;
- your platform (Termux/Android version, OS, browser for UI issues);
- exact steps, what you expected and what happened.

Remove anything private (project paths, file names) from pasted output. Please
search existing issues first. **Do not report security vulnerabilities in
public issues**; see [below](#security-vulnerabilities).

## Pull request workflow

1. For anything larger than a small fix, open an issue first to agree on the
   approach.
2. Keep each pull request focused on one change; avoid unrelated reformatting.
3. Add or update tests, and update `README.md` if behaviour, flags or output
   change.
4. Add a line under **Unreleased** in [`CHANGELOG.md`](CHANGELOG.md) for
   user-visible changes.
5. Run `python -m pytest` and `ruff check .` locally.
6. Push your branch to your fork and open a pull request against `main`,
   filling in the template. CI must pass before review.
7. Address review comments with additional commits; the maintainer may squash
   on merge.

## Commit messages

Use [Conventional Commits](https://www.conventionalcommits.org/), as the
project history does:

```text
<type>(<optional scope>): <short imperative summary>
```

Common types: `feat`, `fix`, `docs`, `test`, `ci`, `refactor`, `perf` and
`chore`; use the `security` scope for hardening (`fix(security): ...`).
Examples:

```text
fix(storage): keep group folders when cleaning temp files
feat(cli): add --json output to refdeck status
docs: clarify Termux Pillow setup
```

Explain *why* in the body when it is not obvious.

## Documentation

- `README.md` is also the project page on PyPI. Link to other repository files
  with absolute URLs (`https://github.com/aditya4f/REFdeck/blob/main/...`),
  because relative links break on PyPI.
- Keep the CLI reference in sync with the real `--help` output, and only
  document commands and flags that exist.
- Prefer concrete, copy-pasteable commands, and mark platform-specific steps
  clearly (Termux, Linux, macOS, Windows).
- Small documentation fixes are very welcome and can go straight to a pull
  request.

## Security vulnerabilities

Please report vulnerabilities **privately** through GitHub's
[private vulnerability reporting](https://github.com/aditya4f/REFdeck/security/advisories/new),
not in issues, pull requests or discussions. See [`SECURITY.md`](SECURITY.md)
for scope and details.

## Releases

Releases are published by the maintainer from tagged commits through Trusted
Publishing; see [`RELEASING.md`](RELEASING.md). Contributors do not need to
bump the version.

## License

REFdeck is released under the [MIT License](LICENSE). By contributing, you
agree that your contributions are licensed under the same terms.
