# REFdeck

[![PyPI](https://img.shields.io/pypi/v/refdeck.svg)](https://pypi.org/project/refdeck/)
[![Python versions](https://img.shields.io/pypi/pyversions/refdeck.svg)](https://pypi.org/project/refdeck/)
[![CI](https://github.com/aditya4f/REFdeck/actions/workflows/build.yml/badge.svg?branch=main)](https://github.com/aditya4f/REFdeck/actions/workflows/build.yml)
[![License: MIT](https://img.shields.io/badge/license-MIT-blue.svg)](https://github.com/aditya4f/REFdeck/blob/main/LICENSE)

**REFdeck** is a lightweight, local-first CLI utility for uploading screenshots, images, vector diagrams, documents, and ZIP reference bundles into a coding project's local reference directory.

It is built for developers working with terminal AI coding agents on **Termux / Android**, mobile browsers, and **remote SSH sessions**, as well as Linux, macOS, and Windows desktops—eliminating manual file transfers across storage folders while keeping files completely local, out of Git commits, and visible to coding agents' `@` file autocomplete.

---

## Table of Contents

- [Why REFdeck Exists](#why-refdeck-exists)
- [Key Features](#key-features)
- [Supported Platforms & Verification Status](#supported-platforms--verification-status)
- [Installation](#installation)
  - [Quick Install (PyPI)](#quick-install-pypi)
  - [Android / Termux (Recommended with `rdinit`)](#android--termux-recommended-with-rdinit)
  - [Linux](#linux)
  - [macOS](#macos)
  - [Windows](#windows)
  - [Verifying Installation](#verifying-installation)
  - [Updating & Uninstalling](#updating--uninstalling)
- [Workflow & Usage](#workflow--usage)
  - [Remote SSH Workflow](#remote-ssh-workflow)
  - [Web Interface](#web-interface)
  - [Reference Naming, Groups & Management](#reference-naming-groups--management)
  - [Clipboard & Browser Integration](#clipboard--browser-integration)
- [CLI Reference](#cli-reference)
  - [`refdeck` (`serve`)](#refdeck-serve)
  - [`refdeck status`](#refdeck-status)
  - [`refdeck open`](#refdeck-open)
  - [`refdeck doctor`](#refdeck-doctor)
  - [`refdeck list` / `rdlist`](#refdeck-list--rdlist)
  - [`refdeck clip` / `rdclip`](#refdeck-clip--rdclip)
  - [`refdeck clean` / `rdclean`](#refdeck-clean--rdclean)
  - [`refdeck rename` / `rdrename`](#refdeck-rename--rdrename)
  - [`refdeck config` / `rdconfig`](#refdeck-config--rdconfig)
  - [`refdeck version`](#refdeck-version)
  - [`rdinit` (POSIX / Termux Bootstrapper)](#rdinit-posix--termux-bootstrapper)
- [Configuration & Storage](#configuration--storage)
  - [User Settings (`settings.json`)](#user-settings-settingsjson)
  - [Custom CLI Commands (`commands.toml`)](#custom-cli-commands-commandstoml)
  - [Environment Variables](#environment-variables)
  - [Storage Layout, Temps & `.gitignore`](#storage-layout-temps--gitignore)
- [Supported File Formats & Upload Limits](#supported-file-formats--upload-limits)
- [Security & Privacy Model](#security--privacy-model)
- [Troubleshooting](#troubleshooting)
- [Project Information](#project-information)
  - [Project Structure](#project-structure)
  - [Development & Testing](#development--testing)
  - [Contributing, Security & Changelog](#contributing-security--changelog)
  - [License](#license)

---

## Why REFdeck Exists

Sharing screenshots, design mockups, logs, or specs with terminal AI coding agents typically requires moving files out of phone galleries or download directories, committing or cleaning up filenames manually, and typing long paths over small keyboards or SSH.

REFdeck turns that into a single local loop:

1. Run `refdeck` inside any project directory.
2. Open the local `http://127.0.0.1:<PORT>/?token=...` URL in your browser.
3. Select files from your phone gallery/camera, drag and drop, or paste (`Ctrl+V`).
4. REFdeck validates file contents, saves them atomically under `refds/`, ensures `.gitignore` excludes `refds/` from Git while `.ignore` keeps it visible to coding-agent `@` file autocomplete, prints ready-to-copy paths in the terminal, and copies them to your system clipboard when available.

REFdeck is a standalone local CLI tool—not a cloud service, background daemon, database, or agent-specific plugin. Uploaded files stay on your machine without cloud transfers or format conversion.

---

## Key Features

- **Zero mandatory runtime dependencies**: Uses Python 3.10+ standard library modules (`http.server`, `argparse`, `zlib`, `xml.etree.ElementTree`, `zipfile`, `pathlib`, `secrets`, `hmac`) packaged with `flit_core>=3.4`. No FastAPI, Pydantic, Rust toolchain, or Node build step required.
- **Multi-format uploads with content verification**: Supports `PNG`, `JPG`/`JPEG`, `WEBP`, `GIF`, `BMP`, sanitized `SVG`, structural `PDF`, strict UTF-8 `TXT`/`MD`, and safely bounded `ZIP` collections.
- **Sequential & smart automatic naming**: Saves generic camera/screenshot names (`IMG_...`, `Screenshot_...`, random hex/UUIDs) into the lowest unused `refN.<ext>` slot while keeping meaningful filenames (`desktop_ui.png`) when `rename_enabled` is `ON`. Deleting or renaming a file never renumbers existing files.
- **Groups, search, sorting & inline management**: Organize files into single-level group folders (`refds/<group>/...`), filter by group or substring, sort (`default`, `newest`, `oldest`, `name`), preview safely inside a modal, rename inline (preserving extension), move across groups, or delete cleanly.
- **Visible to coding-agent `@` autocomplete, invisible to Git**: `refds/` is listed in `.gitignore` and re-included in `.ignore`, so agents such as Claude Code, Codex CLI and opencode suggest uploaded files in `@` mentions while `git add` still skips them. See [Coding-agent `@` autocomplete](#storage-layout-temps--gitignore).
- **Optional SHA-256 deduplication**: Detect exact duplicate file contents before saving (`detect_duplicates`) and return the existing reference path.
- **Multiple path copy formats**: Copy or print paths as absolute (`abs`), project-relative (`rel`), or Markdown (`md`) links from both Web UI and CLI.
- **Mobile-first Web UI with full-page dark mode**: Native multi-file picker, mobile camera capture (`capture="environment"`), individual upload queue with progress/cancel/retry, zero-flash automatic system theme detection (`prefers-color-scheme`) with persistent `System`/`Light`/`Dark` overrides, and live authenticated project directory display (`dir: ...`).
- **Session lifecycle & diagnostics**: `0o600` per-project session tracking prevents accidental duplicate server instances (`--force` to override), auto-cleans stale crashed records, and ships `refdeck doctor` for instant environment checks.
- **Centralized configurable commands (`commands.toml`)**: Rename CLI commands or add aliases without editing source code.

---

## Supported Platforms & Verification Status

Requires **Python 3.10+** (`pyproject.toml` targets Python `3.10` through `3.14`).

| Platform | Verification Status | Notes |
| --- | --- | --- |
| **Android / Termux (`aarch64`)** | **Tested directly** | Python `3.14.10` `.venv`, wheel build/install, `rdinit`, CLI commands, `refdeck doctor`, `/sdcard` & `$HOME` storage, and real device screenshots/camera uploads verified. Live Chromium/Brave touch UI was checked via HTTP client + `node` DOM/VM tests rather than manual screen taps here. |
| **Linux** | **Tested in CI + directly** | Full `pytest` suite on Python `3.10` and `3.14` in CI (plus `aarch64` locally); wheel installs on `3.10`, `3.12` and `3.14` and an sdist install on `3.12`, each with a real-upload smoke test. |
| **macOS** | **Tested in CI** | Full `pytest` suite on Python `3.12` (GitHub-hosted macOS); the release workflow also smoke-tests the published wheel on macOS. Clipboard uses the built-in `pbcopy`. Not yet exercised manually on a desktop browser. |
| **Windows** | **Tested in CI (install & smoke)** | Wheel install, all CLI entry points and a real server upload on Python `3.10` and `3.14`. Windows-specific paths, `SO_EXCLUSIVEADDRUSE`, PID checks, `clip.exe`/PowerShell clipboard and `.cmd` shims are covered by mocked unit tests; the full `pytest` suite is not run on Windows because part of it drives the POSIX `rdinit` script. |

---

## Installation

### Quick Install (PyPI)

```bash
pip install refdeck
```

That's it: REFdeck is pure Python with **no required runtime dependencies**, so the same wheel installs on Linux, macOS, Windows and Android/Termux. It provides the `refdeck`, `rdrename`, `rdlist`, `rdclean`, `rdconfig` and `rdclip` commands (`python -m refdeck` works too).

| Platform | Recommended command |
| --- | --- |
| **Termux** | `pkg install python` then `pip install refdeck` |
| **Linux / macOS** | `pipx install refdeck` (or `python3 -m pip install --user refdeck`, or `pip install refdeck` inside a venv) |
| **Windows** | `py -m pip install refdeck` (or `pipx install refdeck`) |

> On distros that mark the system Python as "externally managed" (Debian/Ubuntu 23.04+, Fedora, Homebrew Python), `pip install` outside a virtual environment is refused; use `pipx` or a venv instead.

Optional extras:

```bash
pip install "refdeck[pillow]"   # extra strict Pillow decode pass for raster images
```

**Upgrade / uninstall:**

```bash
pip install --upgrade refdeck
pip uninstall refdeck
```

`pip uninstall` removes the package and its commands only. Your uploaded references (`refds/` inside each project) and your user settings directory (`~/.config/refdeck` on POSIX/Termux, `%APPDATA%\refdeck` on Windows) are never touched by install, upgrade or uninstall; delete them manually if you no longer want them.

#### Trying a pre-release from TestPyPI

Pre-releases may be published to [TestPyPI](https://test.pypi.org/project/refdeck/) before PyPI. Install them into a throwaway virtual environment, never your main one:

```bash
python3 -m venv refdeck-testpypi
. refdeck-testpypi/bin/activate        # Windows: refdeck-testpypi\Scripts\activate
python -m pip install --index-url https://test.pypi.org/simple/ --no-deps refdeck
refdeck --version
```

`--no-deps` is safe because REFdeck has no runtime dependencies, and it stops pip from pulling look-alike packages from TestPyPI, where anyone can upload anything. For the optional Pillow backend, install Pillow from the real PyPI first (`python -m pip install pillow`). Remove the test install with `deactivate` and by deleting the `refdeck-testpypi` folder.

The sections below cover installing **from source** (Git checkout), including the `rdinit` bootstrapper for Termux.

### Prerequisites (source install)

- **Python 3.10 or newer** (`python --version` or `python3 --version`)
- **`pip`** (or Python `venv` + `ensurepip`)
- **`git`** (to clone from GitHub)

### Android / Termux (Recommended with `rdinit`)

Install Python and optional Termux API utilities (needed for `termux-clipboard-set` and `termux-open-url`), then grant storage access if working inside shared Android storage:

```bash
pkg update
pkg install python git termux-api
termux-setup-storage
```

Clone the repository and bootstrap REFdeck with `rdinit`. `rdinit` creates an isolated `.venv` (or automatically falls back to direct Python mode if `venv`/`pip` cannot be built), installs `refdeck`, and links all commands into `$PREFIX/bin` (or `~/.local/bin` if `$PREFIX` is unset):

```bash
git clone https://github.com/aditya4f/REFdeck.git
./REFdeck/rdinit --install-only
```

Or install manually with `pip`:

```bash
git clone https://github.com/aditya4f/REFdeck.git
cd REFdeck
python -m pip install --user .
```

> **Termux tip**: Working inside `$HOME` (e.g., `~/projects/my-app`) is faster and avoids Android scoped-storage permission quirks on `/sdcard`, though both locations work.

---

### Linux

```bash
git clone https://github.com/aditya4f/REFdeck.git
cd REFdeck
python3 -m venv .venv
source .venv/bin/activate
python -m pip install .
```

For user-global CLI availability without activating a virtual environment each time, use either:

```bash
./REFdeck/rdinit --install-only
```

or user-site installation (ensure `~/.local/bin` is on your `PATH`):

```bash
python3 -m pip install --user .
```

Optional Linux desktop clipboard utilities (`wl-copy` on Wayland, `xclip` or `xsel` on X11) can be installed via your distro package manager (for example `sudo apt install wl-clipboard xclip`).

---

### macOS

```bash
git clone https://github.com/aditya4f/REFdeck.git
cd REFdeck
python3 -m venv .venv
source .venv/bin/activate
python -m pip install .
```

Or bootstrap globally into `~/.local/bin` via `./REFdeck/rdinit --install-only`, or install for your user (`python3 -m pip install --user .`). Clipboard copying uses macOS's built-in `pbcopy`.

---

### Windows

Using **PowerShell** or **Command Prompt** (with Python 3.10+ checked on `PATH`):

```powershell
git clone https://github.com/aditya4f/REFdeck.git
cd REFdeck
py -m pip install --user .
```

Or inside a dedicated virtual environment:

```powershell
git clone https://github.com/aditya4f/REFdeck.git
cd REFdeck
py -m venv .venv
.\.venv\Scripts\Activate.ps1
py -m pip install .
```

Make sure your Python `Scripts` directory (for example `%APPDATA%\Python\Python3xx\Scripts` or `.venv\Scripts`) is on `PATH`. Note that `rdinit` is a POSIX `sh` script intended for Termux/Linux/macOS; on Windows, use `pip install` and `refdeck config commands --install` directly.

---

### Optional Pillow Verification Backend

REFdeck validates all raster images (`PNG`, `JPEG`, `WEBP`, `GIF`, `BMP`) using pure-Python structural parsers by default. To enable an additional strict `Pillow` (`>=10.0.0`) decode pass (useful on desktop/standard Linux environments; requires image native build headers if no wheel exists for your architecture):

```bash
python -m pip install ".[pillow]"
```

---

### Verifying Installation

```bash
refdeck --version
refdeck doctor
```

A healthy `refdeck doctor` output confirms Python version, command configuration, project writability, `.gitignore` and `.ignore` (coding-agent `@` search) state, loopback bind capability, clipboard availability, and browser integration.

---

### Updating & Uninstalling

**Update a PyPI install:**

```bash
python -m pip install --upgrade refdeck
```

Projects you set up with an earlier version get the coding-agent `.ignore` rules the next time you run `refdeck` in them (or press **Sync .gitignore** in the Web UI), as long as `auto_gitignore` is `ON`.

**Update from a cloned checkout:**

```bash
cd REFdeck
git pull
./rdinit --update          # Termux/Linux/macOS with rdinit
# or with pip:
python -m pip install --upgrade .
```

**Uninstall:**

```bash
python -m pip uninstall refdeck
```

If you used `rdinit --install-only` or `rdconfig commands --install`, you may also remove the wrapper links (`refdeck`, `rdinit`, `rdrename`, `rdlist`, `rdclean`, `rdconfig`, `rdclip`) from `~/.local/bin` or `$PREFIX/bin` and delete your user settings directory (`~/.config/refdeck` on POSIX/Termux or `%APPDATA%\refdeck` on Windows).

---

## Workflow & Usage

Start REFdeck inside any project directory:

```bash
cd /path/to/your/project
refdeck
```

Startup prints:

```text
REFdeck v0.1.1

  Project     /path/to/your/project
  Storage     /path/to/your/project/refds/
  Server      http://127.0.0.1:44459
  Status      running

  Upload URL:
    http://127.0.0.1:44459/?token=<256-bit-session-token>

  Browser     opened automatically

Press Ctrl+C to stop.
```

Upload files through the browser; REFdeck immediately prints each saved absolute path in the terminal and copies it to the system clipboard when `auto_clipboard` is `ON`. Press `Ctrl+C` (or send `SIGTERM`) to shut down cleanly and delete temporary staging files and the active session record.

### Remote SSH Workflow

On the remote server (inside your project):

```bash
refdeck --no-browser --port 8765
```

Note: REFdeck automatically suppresses automatic browser opening whenever `SSH_CONNECTION`, `SSH_CLIENT`, or `SSH_TTY` is detected in the environment.

In a local terminal, forward the port exclusively over SSH:

```bash
ssh -L 8765:127.0.0.1:8765 user@remote-host
```

Open the printed `http://127.0.0.1:8765/?token=...` URL in your local browser.

Use the **same port number** on both ends and open it as `127.0.0.1` (not `localhost`): REFdeck validates the `Host`/`Origin` headers against `127.0.0.1:<server port>` and rejects anything else with `403`.

### Web Interface

1. **Authentication**: Opening `http://127.0.0.1:PORT/?token=...` authenticates immediately and replaces the query string with `/#token=...` plus a per-port `sessionStorage` fallback so background reloads on mobile Android do not lose the active session. If accessed without a token, a **Session Token Required** card lets you paste the token manually.
2. **Project & Storage Header**: Displays `Save into refds/` (or your active `storage_dir`) along with `dir: /path/to/your/project`, project name, current upload limit, and active smart-rename/dedup flags.
3. **Uploading Files**:
   - Optionally enter or pick a single-level **Group** (e.g., `ui`, `docs`, `api`; leave blank for root `refds/`).
   - Pick files via **Choose Files** (multi-select), **Camera** (Android/mobile back camera capture via `capture="environment"`), drag-and-drop, or clipboard paste (`Ctrl+V` when not focused in a text input).
   - **Upload Queue** tracks each file independently with animated progress, **Cancel**, and **Retry** controls.
4. **Managing References**:
   - Filter stored references via **Search filename...** (matches filename, `group/name`, or format), **Filter by group** (`All groups`, `default`, or group names), and **Sort** (`Newest`, `Oldest`, `Filename`).
   - Click any filename or **Preview** to open the safe preview modal (images and SVGs render via authenticated `blob:` URLs, `TXT`/`MD` files display escaped text up to `256 KB`, and `PDF` files offer a local blob download/open link).
   - Copy paths per item (**Abs**, **Rel**, **MD**) or copy every listed absolute path with **Copy All Paths**.
   - Click **Rename** to change the filename stem while keeping the validated extension, **Move** to switch logical groups without renaming existing files, or **Delete** to remove an individual file.
5. **Settings & Theme**:
   - Switch to the **Settings** tab to configure **Appearance** (`System` | `Light` | `Dark`), toggle **Smart Rename**, **Duplicate Check (SHA-256)**, **Auto Clipboard**, **Auto .gitignore**, **Auto-Open Browser**, adjust **Storage Folder**, **Max File Size (MB)**, and **Max Files / Upload**, reset defaults, manually **Sync .gitignore** (updates both `.gitignore` and `.ignore`), **Clear All References** (2-step click confirmation; removes root and grouped references and reports any file it could not delete), or copy configured CLI commands. Changing **Storage Folder** is saved immediately for CLI tools, but the running server keeps saving into its current folder until restarted (the UI shows a warning).
   - Header theme button cycles modes (`System` -> opposite of resolved -> alternate -> `System`), persists in `localStorage`, follows `prefers-color-scheme` changes automatically in `System` mode, and renders full-page dark mode before first paint with no theme flash.

### Reference Naming, Groups & Management

- **Smart Rename (`rename_enabled = ON`, default)**:
  - Random/generic names (such as `IMG_20261212_120000.png`, `Screenshot_2026-12-12.jpg`, `PXL_...`, `WA0001.jpg`, UUIDs, hex hashes, or purely numeric stems) automatically receive sequential names `ref1.<ext>`, `ref2.<ext>`, using the **lowest unused positive integer** inside the target directory (`refds/` or `refds/<group>/`).
  - Meaningful filenames (such as `desktop_ui.png` or `architecture_notes.md`) are sanitized to safe characters (`[A-Za-z0-9_-]`) and kept. Collisions get numeric suffixes (`_2`, `_3`, ...).
- **Smart Rename `OFF` (`rdrename OFF`)**: All valid sanitized stems are preserved rather than converted to `refN`.
- **Immutability of existing files**: Deleting or renaming `ref2.png` leaves `ref3.png` untouched and frees slot `2` for the next sequential upload.

### Clipboard & Browser Integration

- **Clipboard backends** (checked in order):
  1. `termux-clipboard-set` (Termux / Android, requires `termux-api`)
  2. `pbcopy` (macOS)
  3. `clip` (UTF-16LE BOM) then PowerShell `Set-Clipboard` (Windows)
  4. `wl-copy` when `WAYLAND_DISPLAY` is set, then `xclip -selection clipboard` or `xsel --clipboard --input` when `DISPLAY` is set (Linux/BSD)
- Clipboard failure never aborts uploads or CLI commands; paths always print to stdout as a fallback.
- **Browser launch**: Calls `termux-open-url` first when installed, then `termux-open` on Termux/Android, then Python's `webbrowser.open(url, new=2)`. Disabled under SSH, when `--no-browser` is passed, or when `open_browser_default` is `OFF`.

---

## CLI Reference

REFdeck exposes both unified `refdeck <subcommand>` invocations and standalone shortcut scripts (`rdrename`, `rdlist`, `rdclean`, `rdconfig`, `rdclip`), all customizable via `commands.toml`.

> Note: When calling subcommands through `refdeck`, place the subcommand first (`refdeck list -d /path`, not `refdeck -d /path list`). All commands respect `NO_COLOR`, `TERM=dumb`, narrow terminal widths, and suppress stack traces unless `-v` / `--verbose` is passed.

### `refdeck` (`serve`)

Start the local HTTP upload server for a project directory.

**Syntax:**

```text
refdeck [serve] [-h] [-p PORT] [--no-browser] [-d DIRECTORY] [-s STORAGE] [--force] [-v] [-V]
```

**Options:**

| Flag | Default | Description |
| --- | --- | --- |
| `-p`, `--port PORT` | Automatic | TCP port (`1`–`65535`) on `127.0.0.1`. Errors clearly on `EADDRINUSE` / `EACCES`. |
| `--no-browser` | `False` | Do not launch a browser automatically on startup. |
| `-d`, `--directory DIRECTORY` | Current directory | Target project directory. |
| `-s`, `--storage STORAGE` | Configured `storage_dir` (`refds`) | Override storage folder name inside project. |
| `--force` | `False` | Start even if an active session already exists for this project. |
| `-v`, `--verbose` | `False` | Display active limits (`max_mb`, batch cap, rename/dedup state) and full tracebacks on unexpected errors. |
| `-V`, `--version` | — | Print `REFdeck v0.1.1` and exit. |

**Examples:**

```bash
refdeck
refdeck --port 8765 --no-browser
refdeck -d ~/projects/webapp -s assets --force
```

---

### `refdeck status`

Display project directory, storage initialization/reference count/groups, and active server session status (auto-cleaning stale session files left by crashed processes).

**Syntax:**

```text
refdeck status [-h] [-d DIRECTORY] [-s STORAGE] [--json] [-v]
```

| Flag | Default | Description |
| --- | --- | --- |
| `-d`, `--directory DIRECTORY` | Current directory | Project directory to inspect. |
| `-s`, `--storage STORAGE` | Configured `storage_dir` | Storage folder name override. |
| `--json` | `False` | Output structured JSON (omits session auth tokens). |
| `-v`, `--verbose` | `False` | Reserved verbosity flag accepted by parser. |

**Examples:**

```bash
refdeck status
refdeck status --json
refdeck status -d ~/projects/webapp -s assets
```

---

### `refdeck open`

Re-open the upload URL of an already running REFdeck server session for the project.

**Syntax:**

```text
refdeck open [-h] [-d DIRECTORY] [-v]
```

| Flag | Default | Description |
| --- | --- | --- |
| `-d`, `--directory DIRECTORY` | Current directory | Project directory with an active server session. |
| `-v`, `--verbose` | `False` | Extra verbosity flag. |

Exits `1` with a hint to run `refdeck` if no live session is active for that project.

---

### `refdeck doctor`

Run non-destructive diagnostics (no probe writes, no temp-file sweeps, works on read-only folders) on Python, image validator backend, `commands.toml`, project/storage permissions, `.refdeck_tmp_*` leftovers, `.gitignore`, whether references are visible to coding-agent `@` file search (`.ignore`), clipboard backend, browser launcher, loopback networking, and active/stale sessions.

**Syntax:**

```text
refdeck doctor [-h] [-d DIRECTORY] [-s STORAGE] [--json] [-v]
```

| Flag | Default | Description |
| --- | --- | --- |
| `-d`, `--directory DIRECTORY` | Current directory | Target project directory. |
| `-s`, `--storage STORAGE` | Configured `storage_dir` | Storage folder name override. |
| `--json` | `False` | Output JSON report (`version`, `healthy`, `settings_path`, `checks`). |
| `-v`, `--verbose` | `False` | Print resolved `settings.json` path alongside checks. |

Exits `0` when all critical checks pass (`ok`/`warn`), or `1` if any check reports `fail`.

**Example output:**

```text
REFdeck doctor (v0.1.1)

  ok    python            Python 3.14.10 on Termux/Android (aarch64)
  ok    image-validator   pure-Python validator active (zero native deps)
  ok    commands          loaded (/path/to/REFdeck/commands.toml)
  ok    project           /path/to/my-project
  ok    storage           /path/to/my-project/refds/ (3 reference(s), 1 group(s))
  ok    gitignore         lists 'refds/'
  ok    agent search      .ignore re-includes 'refds/' for @ file search
  ok    clipboard         termux-clipboard-set (/data/data/com.termux/files/usr/bin/termux-clipboard-set)
  ok    browser           termux-open-url available
  ok    network           can bind loopback 127.0.0.1
  ok    session           no active server in this project (0 running elsewhere)

All critical checks passed.
```

---

### `refdeck list` / `rdlist`

List managed references inside the project storage folder without modifying or creating storage if absent.

**Syntax:**

```text
rdlist [-h] [-d DIRECTORY] [-s STORAGE] [-g GROUP] [-q SEARCH]
       [--sort {default,newest,oldest,name}] [--paths] [--relative]
       [--markdown] [--json] [-v] [-V]
```

| Flag | Default | Description |
| --- | --- | --- |
| `-d`, `--directory DIRECTORY` | Current directory | Target project directory. |
| `-s`, `--storage STORAGE` | Configured `storage_dir` | Storage folder override. |
| `-g`, `--group GROUP` | All groups | Filter to one group (`default` selects root files only). |
| `-q`, `--search SEARCH` | `""` | Substring filter matching filename, `ref_key`, or format. |
| `--sort` | `default` | `default` (root first, `refN` numerically ordered), `newest`, `oldest`, or `name`. |
| `--paths` | `False` | Print absolute file paths only (one per line). |
| `--relative` | `False` | Print project-relative paths only (one per line). |
| `--markdown` | `False` | Print Markdown snippets (`![stem](rel)` for images/SVGs, `[name](rel)` for docs). |
| `--json` | `False` | Output JSON array with metadata and paths. |
| `-v`, `--verbose` | `False` | Show storage header details and diagnostic errors. |
| `-V`, `--version` | — | Show version and exit. |

**Examples:**

```bash
refdeck list
rdlist --group ui --sort newest
rdlist -q spec --markdown
rdlist --paths
```

---

### `refdeck clip` / `rdclip`

Format and copy stored reference paths to the system clipboard (printing the formatted output to stdout as fallback). Defaults to the most recently modified reference if no filenames or `--all` are passed.

**Syntax:**

```text
rdclip [-h] [-a] [-g GROUP] [--format {abs,rel,md}] [--relative] [--markdown]
       [-d DIRECTORY] [-s STORAGE] [-v] [-V] [filenames ...]
```

| Argument / Flag | Default | Description |
| --- | --- | --- |
| `filenames` | Most recent reference | Specific filename(s) or `group/filename` keys. If bare filename matches multiple groups, REFdeck asks you to qualify with `group/name`. |
| `-a`, `--all` | `False` | Copy all references (optionally scoped by `--group`). |
| `-g`, `--group GROUP` | All groups | Scope `--all` or newest lookup to a group (`default` for root). |
| `--format {abs,rel,md}` | `abs` | Choose absolute paths (`abs`), project-relative paths (`rel`), or Markdown links (`md`). |
| `--relative` | `False` | Shortcut for `--format rel`. |
| `--markdown` | `False` | Shortcut for `--format md`. |
| `-d`, `--directory DIRECTORY` | Current directory | Project directory. |
| `-s`, `--storage STORAGE` | Configured `storage_dir` | Storage folder override. |
| `-v`, `--verbose` | `False` | Print clipboard backend error details on failure. |
| `-V`, `--version` | — | Show version and exit. |

**Examples:**

```bash
rdclip
rdclip ref1.png ui/login.png --format rel
rdclip --all --markdown --group docs
```

---

### `refdeck clean` / `rdclean`

Safely delete named managed files, references older than a duration, abandoned `.refdeck_tmp_*` staging fragments, or all references inside project storage.

**Syntax:**

```text
rdclean [-h] [-a] [--older-than OLDER_THAN] [--temps] [-g GROUP] [-y]
        [-d DIRECTORY] [-s STORAGE] [-v] [-V] [filenames ...]
```

| Argument / Flag | Default | Description |
| --- | --- | --- |
| `filenames` | — | Specific file(s) (`ref1.png`, `ui/flow.png`) to delete. |
| `-a`, `--all` | `False` | Delete all managed references (or within `--group`). |
| `--older-than OLDER_THAN` | — | Delete references older than duration (suffixes: `s`, `m`, `h`, `d`, `w`, e.g., `30m`, `24h`, `7d`, `2w`). |
| `--temps` | `False` | Remove abandoned `.refdeck_tmp_*` temp files in storage. Can stand alone or combine with `--all`/`--older-than`/named cleanup. If a REFdeck server is running for the project, temp files modified in the last 10 minutes are kept so in-flight uploads are not deleted. |
| `-g`, `--group GROUP` | All groups | Scope `--all` or `--older-than` to one group (`default` for root). |
| `-y`, `--yes` | `False` | Skip interactive `[y/N]` confirmation for `--all` or `--older-than` bulk deletions (required in non-interactive shells). |
| `-d`, `--directory DIRECTORY` | Current directory | Project directory. |
| `-s`, `--storage STORAGE` | Configured `storage_dir` | Storage folder override. |
| `-v`, `--verbose` | `False` | Show full diagnostics on unexpected errors. |
| `-V`, `--version` | — | Show version and exit. |

Non-REFdeck files, symlinks, and paths outside storage cannot be deleted by `rdclean`.

**Examples:**

```bash
rdclean ref2.png
rdclean --temps
rdclean --older-than 7d --group drafts -y
rdclean --all -y
```

---

### `refdeck rename` / `rdrename`

Inspect or toggle smart filename preservation (`ON` / `OFF`) globally across sessions.

**Syntax:**

```text
rdrename [-h] [-v] [-V] [mode]
```

| Argument / Flag | Default | Description |
| --- | --- | --- |
| `mode` | `status` (omitted) | `ON`, `OFF`, or `status` (case-insensitive). |
| `-v`, `--verbose` | `False` | Print resolved `settings.json` path. |
| `-V`, `--version` | — | Show version and exit. |

**Examples:**

```bash
rdrename
rdrename OFF
refdeck rename ON
```

---

### `refdeck config` / `rdconfig`

Inspect or update persistent user configuration (`settings.json`) and manage `commands.toml` executable wrappers/shell aliases.

**Syntax:**

```text
rdconfig [-h] [--install] [--bin-dir BIN_DIR] [--shell SHELL] [--json]
         [-v] [-V] [{show,set,reset,commands}] [key] [value]
```

| Action / Flag | Description |
| --- | --- |
| `show` (default) | Display current user configuration (`--json` supported). |
| `set <key> <value>` | Validate and save one setting key atomically (`ON`/`OFF`/`true`/`false`/`1`/`0` for booleans). |
| `reset` | Reset all settings in `settings.json` to defaults. |
| `commands` | Inspect active command names and aliases from `commands.toml`. |
| `--install` | With `commands`: validate `commands.toml` and write executable wrappers (`sh` on POSIX/Termux, `.cmd` on Windows) plus `.refdeck-commands.json` manifest into target bin directory. Existing files are only replaced if REFdeck created them (manifest) or they are REFdeck launchers; any other file with the same name aborts the install before anything is written. |
| `--bin-dir BIN_DIR` | Override destination bin directory for `commands --install`. |
| `--shell {bash,zsh,termux,powershell,cmd}` | Print ready-to-paste interactive shell aliases/functions/`doskey` macros. |
| `--json` | Output JSON (`show`, `set`, `reset`, `commands`). |
| `-v`, `--verbose` | Print resolved settings/commands paths. |
| `-V`, `--version` | Show version and exit. |

**Examples:**

```bash
rdconfig show
rdconfig set max_file_size_mb 30
rdconfig set detect_duplicates ON
rdconfig set storage_dir refs
rdconfig commands --install
rdconfig commands --shell bash
```

---

### `refdeck version`

Print installed REFdeck version (`-v` / `--verbose` also prints Python version and OS/architecture).

**Syntax:**

```text
refdeck version [-h] [-v]
```

---

### `rdinit` (POSIX / Termux Bootstrapper)

Self-locating repository launcher for Termux, Linux, and macOS. Detects its cloned repository directory even via symlinks, builds/validates `.venv` (automatically falling back to `--direct` Python mode if `venv` or `pip` inside `.venv` cannot run), links commands into `$PREFIX/bin` or `~/.local/bin`, updates PATH in shell rc files (unless `RDINIT_SKIP_RC` is set), and runs `refdeck`.

```text
Usage: rdinit [RDINIT_OPTIONS] [REFDECK_OPTIONS]
```

| Flag | Description |
| --- | --- |
| `--install-only`, `--setup` | Install `.venv`/direct mode and PATH command links without starting the server. |
| `--reinstall` | Reinstall REFdeck into `.venv`. |
| `--update` | Reinstall REFdeck from the local checkout with `pip install --upgrade -e <repo>` (pull the repo first to get new code; REFdeck has no runtime dependencies to upgrade). |
| `--direct` | Skip `.venv` creation and invoke system Python directly with `PYTHONPATH`. |
| `--run` | Launch `refdeck` even when called directly inside the cloned `REFdeck` repo directory. |
| `--help`, `-h`, `--rdinit-help` | Show `rdinit` usage and exit. |

Any other flags or subcommands (such as `rdinit --port 8765`, `rdinit doctor`, `rdinit status`, `rdinit -V`) pass cleanly through to `refdeck`.

---

## Configuration & Storage

### User Settings (`settings.json`)

User settings live in JSON at:

- **Linux / macOS / Termux**: `${XDG_CONFIG_HOME:-~/.config}/refdeck/settings.json`
- **Windows**: `%APPDATA%\refdeck\settings.json`
- **Override**: `$REFDECK_CONFIG_DIR/settings.json`

| Key | Type & Constraints | Default | Effect |
| --- | --- | --- | --- |
| `rename_enabled` | Boolean | `true` (`ON`) | Map generic/random filenames to `refN`; keep meaningful names. |
| `detect_duplicates` | Boolean | `false` (`OFF`) | Skip saving files whose SHA-256 hash matches an existing reference in storage. |
| `auto_clipboard` | Boolean | `true` (`ON`) | Copy uploaded/renamed/moved paths to clipboard automatically during server runs. |
| `auto_gitignore` | Boolean | `true` (`ON`) | On startup, ensure `<storage_dir>/` is listed in project `.gitignore` (kept out of Git) and re-included in project `.ignore` (visible to coding-agent `@` file search). When `OFF`, REFdeck touches neither file. |
| `open_browser_default` | Boolean | `true` (`ON`) | Attempt to open the upload URL automatically on `refdeck` start. |
| `storage_dir` | String matching `^[A-Za-z0-9._-]{1,48}$` (disallows `.`, `..`, `.git`) | `"refds"` | Default directory name inside each project. A running server keeps its folder until restarted. |
| `max_file_size_mb` | Integer (`1`–`100`) | `15` | Per-file upload limit in megabytes. |
| `max_files_per_request` | Integer (`1`–`50`) | `20` | Maximum files accepted in a single upload HTTP request. |

### Custom CLI Commands (`commands.toml`)

Command names and aliases are decoupled from Python functions via [commands.toml](https://github.com/aditya4f/REFdeck/blob/main/commands.toml):

```toml
[commands]
serve = "refdeck"
rename = "rdrename"
list = "rdlist"
clean = "rdclean"
config = "rdconfig"
clip = "rdclip"

[aliases]
serve = []
rename = []
list = []
clean = []
config = []
clip = []
```

**Resolution precedence:**

1. File pointed to by `REFDECK_COMMANDS_FILE` (must exist if set)
2. Repository `commands.toml` overlaid with user `${CONFIG_DIR}/commands.toml`
3. Built-in defaults

**Validation rules:** Every primary name and alias across `[commands]` and `[aliases]` must be unique (case-insensitively), match `^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$`, not be `rdinit` or a Windows reserved device name (`CON`, `PRN`, `AUX`, `NUL`, `COM1`–`COM9`, `LPT1`–`LPT9`), and not end with `.exe`, `.bat`, `.cmd`, `.ps1`, `.sh`, or `.py`.

After editing your user `commands.toml`, apply changes with:

```bash
rdconfig commands --install
```

### Environment Variables

| Variable | Purpose |
| --- | --- |
| `REFDECK_CONFIG_DIR` | Override directory holding `settings.json`, `commands.toml`, and `sessions/`. |
| `REFDECK_COMMANDS_FILE` | Explicit path to an override `commands.toml`. |
| `RDINIT_VENV_DIR` | Override virtual environment location used by `rdinit` (default: `<repo>/.venv`). |
| `RDINIT_BIN_DIR` | Override destination directory for command symlinks/shims (`rdinit` and `rdconfig commands --install`). |
| `RDINIT_SKIP_RC` | When non-empty, `rdinit` skips appending `PATH` exports to `.bashrc`/`.zshrc`/`.profile`. |
| `NO_COLOR`, `CLICOLOR=0`, `TERM=dumb` | Disable ANSI colors in CLI output. `FORCE_COLOR` / `CLICOLOR_FORCE` forces color. |
| `SSH_CONNECTION`, `SSH_CLIENT`, `SSH_TTY` | Detected automatically to disable browser auto-open in SSH sessions. |

### Storage Layout, Temps & `.gitignore`

Inside a project (`my-project/`):

```text
my-project/
├── .gitignore            # `<storage_dir>/` appended safely if auto_gitignore is ON
├── .ignore               # re-includes `<storage_dir>/` for agent `@` file search (auto_gitignore ON)
└── refds/                # or custom configured storage_dir
    ├── ref1.png          # root ("default") group
    ├── architecture.md
    └── ui/               # optional single-level group subdirectory
        ├── ref1.jpg
        └── login_flow.png
```

- **Group constraints**: Optional single-level names (`^[A-Za-z0-9][A-Za-z0-9_-]{0,47}$`, excluding reserved device names and `refdeck_tmp*`; `"default"` maps to root).
- **Atomic staging & temp cleanup**: Multipart streams write directly to `.refdeck_tmp_*` (`0o600` on POSIX) before validation and atomic commit (`os.link` or `O_CREAT|O_EXCL` copy fallback). Any incomplete temp file is discarded on error/shutdown, and orphaned temps older than `3600` seconds (`1 hour`) are swept automatically when the server or `rdclean` initializes storage (or immediately via `refdeck clean --temps`, which keeps recent temps while a server is running). Inspection commands (`status`, `doctor`, `list`, `clip`) never sweep or write. Committed references get mode `0o644` minus your umask whether they were hard-linked or copied.
- **`.gitignore` safety**: Creates `.gitignore` atomically (`O_CREAT|O_EXCL`) if missing, appends `<storage_dir>/` using the file's existing `\n` or `\r\n` newline style without touching unrelated lines, skips duplicates (`refds`, `refds/`, `/refds`, `/refds/`), and never follows symlinked or overwrites read-only `.gitignore` files (printing a warning instead).
- **Coding-agent `@` autocomplete (`.ignore`)**: Coding agents list files for `@` mentions with ripgrep-style discovery, which honours `.gitignore`, so the `refds/` entry that keeps references out of Git also hid them from `@` suggestions. REFdeck therefore also writes these rules to the project's `.ignore`, a file that ripgrep-style tools read with higher priority than `.gitignore` and that **Git never reads**:

  ```gitignore
  !/refds/
  !/refds/**
  /refds/**/.refdeck_tmp_*
  ```

  (With a custom `storage_dir`, its name replaces `refds`.) References become visible to `@` autocomplete (including group folders and files matched by broader patterns such as `*.png`), in-flight `.refdeck_tmp_*` fragments stay hidden, and `git status` / `git add -A` still ignore `refds/`. `.ignore` is managed with the same safeguards as `.gitignore` (appended with the existing newline style, never through a symlink, read-only files left alone with a warning). A rule in your own `.ignore` that hides `refds/` is respected. `.ignore` contains no reference data, so committing it is harmless and lets collaborators' agents see their own `refds/` too. Running **Sync .gitignore** in the Web UI applies both files.

  | Agent | `@` autocomplete of `refds/` (REFdeck 0.1.1) |
  | --- | --- |
  | Claude Code (v2.1.352) | Verified (real TUI, Termux/Android) |
  | OpenAI Codex CLI (v0.177.4) | Verified (real TUI, Termux/Android) |
  | opencode (v2.5.0) | Verified (real TUI, Termux/Android) |
  | Any other agent or editor (for example Aider or Gemini CLI) | Not verified. Tools that list files only through Git (`git ls-files`) or apply `.gitignore` rules themselves do not read `.ignore` and may still hide `refds/`. Reference files by path (`refds/ref1.png`), which REFdeck prints and copies. |
- **Sessions**: Active sessions write metadata (`pid`, `project_dir`, `storage_dir`, `host`, `port`, `url`, `started_at`, `version`) to `<user_config_dir>/sessions/<sha256_prefix>.json` (`0o700` dir, `0o600` file). Stale sessions whose PID is dead or port is unreachable are cleaned automatically by `refdeck`, `refdeck status`, and `refdeck open`.

---

## Supported File Formats & Upload Limits

Formats are detected strictly from magic headers and file structure—never from client MIME types or extensions alone (except `.txt`/`.md` UTF-8 detection and requiring explicit `.zip` extension for ZIP collections).

| Format | Canonical Ext | Validation & Safety Limits |
| --- | --- | --- |
| **PNG** | `.png` | Magic header, IHDR dimension/pixel check (`<=16384x16384`, `<=90,000,000` px), chunk CRC verification, max `4096` chunks, bounded streaming `zlib` scanline decompression (`<=320 MB` and exact expected byte match), IEND check. |
| **JPEG / JPG** | `.jpg` | `FF D8 FF` magic, marker segment bounds, SOF dimension/pixel check (`<=90,000,000` px), SOS scan through `FF D9` EOI. |
| **WEBP** | `.webp` | RIFF/`WEBP` container, `VP8 `/`VP8L`/`VP8X` frame dimension validation, animated `ANMF` bounds (`<=1000` frames, `<=8 * max_image_pixels` cumulative). |
| **GIF** | `.gif` | `GIF87a`/`GIF89a`, logical screen + image descriptor bounds, LZW minimum code size check, frame count `<=1000`, cumulative pixel cap. |
| **BMP** | `.bmp` | `BM` magic, DIB header (`12`/`40`/`52`/`56`/`64`/`108`/`124` bytes), planes/bit-depth checks, uncompressed payload length check. |
| **SVG** | `.svg` | Max `2 MB` (`min(max_file_size_bytes, 2 MB)`), UTF-8 without NUL, `<=10,000` XML elements, root `<svg>`, rejects `<!DOCTYPE>`/`<!ENTITY>`/`<?xml-stylesheet`, `<script>`, `<foreignObject>`, `<iframe>`, `<object>`, `<embed>`, `<applet>`, `<meta>`, `<link>`, `<base>`, `<html>`, `<body>`, `<form>`, `<input>`, `on*` event attributes, `javascript:`/`vbscript:`/active `data:` URIs, `@import`, and external `http(s):` CSS `url(...)`. |
| **PDF** | `.pdf` | Checks `%PDF-[12].[0-9]` header, `%%EOF` within final `2 KB`, and `obj`/`endobj` markers on small PDFs. *(See Security Limitations regarding active PDF actions.)* |
| **TXT / MD** | `.txt`, `.md` | Strict UTF-8 decoding across bounded chunks; rejects NUL bytes, binary control chars (`<32` other than `\n`, `\r`, `\t`), and empty files. |
| **ZIP collection** | `.zip` | Requires `.zip` extension + `PK` signature. Skips `__MACOSX/`, `.DS_Store`, `Thumbs.db`, `._*`. Rejects encrypted entries (`flag_bits & 0x1`), ZIP symlinks (`0o120000`), path traversal/absolute/drive paths, `compress_size == 0` with `file_size > 1024`, nested ZIPs, `>25` entries, any entry `> max_file_size_bytes` or exceeding declared `file_size`, and `>50 MB` cumulative decompressed bytes. Each member is independently validated before atomic commit. |

**Explicitly rejected formats (`415`):** `RAR`, `7Z`, `TAR`, `GZIP`, `BZIP2`, `XZ`, `ZSTD`, `CAB`, disguised ZIP headers without `.zip`, executables, HTML, and unsupported image formats such as HEIC/AVIF/TIFF.

**Concurrency & Request Bounds:**

- Max per-file size: `15 MB` default (`1`–`100 MB` configurable)
- Max files per request: `20` default (`1`–`50` configurable)
- Max HTTP upload body: `max_files * max_file_size + 2 MB`
- Bounded concurrent uploads: `4` active processor slots (`threading.Semaphore(4)`)
- HTTP socket timeout: `60` seconds

---

## Security & Privacy Model

- **Network isolation**: Server binds exclusively to `127.0.0.1` (`SO_REUSEADDR` on POSIX, `SO_EXCLUSIVEADDRUSE` on Windows). Strict `Host` validation rejects non-matching hostnames (preventing DNS rebinding). Note: any local process on the same machine could still see localhost ports, so REFdeck relies on per-session token authentication and user-private `0o600` session files.
- **Session token authentication**: Each server launch generates a fresh `secrets.token_urlsafe(32)` token invalidated upon exit. All `/api/*` endpoints verify `X-REFdeck-Token` or `Authorization: Bearer ...` in constant time (`hmac.compare_digest`). HTTP access logs are suppressed so tokens are not printed to server logs.
- **CSRF & Fetch Metadata protection**:
  - Top-level `GET /` allows `Sec-Fetch-Site: none`, `same-origin`, and top-level `navigate`/`document` launches (compatible with mobile Android browsers) while blocking cross-site subresource/iframe embeds (`Sec-Fetch-Dest: iframe`). Note that `GET /` and `/static/*` serve only the unprivileged UI shell and never expose `project_dir`, reference filenames, or settings until `/api/*` is authenticated.
  - All `/api/*` requests require valid session authentication **and** enforce exact matching localhost `Origin`, `Referer` origin (when sent), `Sec-Fetch-Site: same-origin` (when sent), and reject `Sec-Fetch-Mode: navigate` on non-GET/HEAD requests across all HTTP methods.
- **Browser security headers**: `X-Content-Type-Options: nosniff`, `X-Frame-Options: DENY`, `Referrer-Policy: no-referrer`, `Cache-Control: no-store`, `Cross-Origin-Resource-Policy: same-origin`, `Cross-Origin-Opener-Policy: same-origin`, `Permissions-Policy: camera=(), microphone=(), geolocation=()`, strict `Content-Security-Policy` (`default-src 'none'; script-src 'self'; style-src 'self'; connect-src 'self'; img-src 'self' blob:; base-uri 'none'; form-action 'self'; frame-ancestors 'none'`), and `Content-Security-Policy: sandbox` on `/api/references/content`.
- **Filesystem containment**: Rejects `..`, `/`, `\`, NUL bytes, reserved Windows device names, symlinked project storage/group dirs, and symlinked targets (`O_DIRECTORY | O_NOFOLLOW` descriptor checks + `os.lstat` validation + non-overwriting atomic link, with a conflict-checked `rename` fallback on filesystems without hard links such as Android shared storage; that fallback cannot guard against another program creating the same name at the same instant). Never performs recursive deletes.
- **Privacy**: 100% local execution, zero external requests, zero analytics, zero cloud storage.
- **Reporting vulnerabilities**: please use [private vulnerability reporting](https://github.com/aditya4f/REFdeck/security/advisories/new), not public issues. See [SECURITY.md](https://github.com/aditya4f/REFdeck/blob/main/SECURITY.md).

### Honest Limitations

- **Single localhost session scope**: Designed for single-developer local/SSH workflows; not intended as a multi-user network server (never expose publicly via reverse proxy without independent auth/TLS).
- **PDF inspection is structural only**: `_validate_pdf_file` checks header, `%%EOF`, and basic `obj`/`endobj` structure; it does **not** strip or sanitize embedded PDF `/JavaScript` actions, launch actions, or attachments inside untrusted PDFs. Only upload/open PDFs you intend to inspect in your project.
- **Unsupported mobile container formats**: Camera modes configured for `HEIC`/`AVIF` or `DNG` RAW files are rejected (`415`); switch phone camera output to JPEG or upload PNG/JPEG screenshots.

---

## Troubleshooting

Run `refdeck doctor` inside your project directory first—every failed check includes an actionable hint.

| Issue | Solution |
| --- | --- |
| **`command not found` after `pip install --user .`** | Add your Python user bin dir to `PATH`: `~/.local/bin` on Linux/macOS, `$PREFIX/bin` or `~/.local/bin` on Termux, or `%APPDATA%\Python\Python3xx\Scripts` on Windows. Alternatively run `./REFdeck/rdinit --install-only` on POSIX/Termux. |
| **Python < 3.10 error** | Install Python 3.10+ (`pkg install python` on Termux, system package / pyenv / python.org installer on desktop). |
| **Broken `.venv` / `No such file or directory: .venv/bin/python3`** | Run `./REFdeck/rdinit --reinstall`, or pass `./REFdeck/rdinit --direct` if your environment lacks `venv`/`ensurepip`. |
| **`Auth required` / token missing in browser** | Open the full `Upload URL` (`http://127.0.0.1:PORT/?token=...`) printed at startup, or paste the token from the terminal into **Session Token Required**. |
| **`Invalid Host header` or `Cross-site fetch metadata rejected`** | Access the exact `http://127.0.0.1:<PORT>` host printed in the terminal (not `http://localhost:<PORT>` or a third-party domain/iframe). |
| **`REFdeck server already running for this project`** | Run `refdeck open` to re-open its URL, `refdeck status` to inspect, or `refdeck --force` to launch an additional instance. |
| **Port conflict (`EADDRINUSE`)** | Omit `--port` to bind a free ephemeral port automatically, or pass another port >= 1024 with `--port <PORT>`. |
| **Permission error or `/sdcard` issues on Termux** | Run `termux-setup-storage` and grant Android Files permission, or keep active coding repositories under Termux `$HOME` (`~/projects/...`). |
| **Uploaded files missing from an agent's `@` autocomplete** | Run `refdeck doctor` and check the `agent search` line. If the agent was already running when `.ignore` was created, restart it in case it cached its file list. If `Auto .gitignore` is `OFF`, either turn it on or add the three `.ignore` rules from [Storage Layout](#storage-layout-temps--gitignore) yourself. Agents that list files only through Git ignore `.ignore`; paste the printed path instead. |
| **Clipboard unavailable** | On Termux install `termux-api` (`pkg install termux-api`) and grant Android permission in the Termux:API app; on Linux desktop install `wl-copy`, `xclip`, or `xsel`. CLI and Web UI always still output paths when clipboard copying is unavailable. |
| **Large camera photo fails (`413` size limit)** | Increase the limit in the web **Settings** tab or via `rdconfig set max_file_size_mb 35` (supports up to `100` MB). |
| **`commands.toml` error on startup** | Run `rdconfig commands` to see the validation conflict (duplicate name, reserved Windows name, invalid characters) and fix `~/.config/refdeck/commands.toml` or `$REFDECK_COMMANDS_FILE`. |

---

## Project Information

### Project Structure

```text
REFdeck/
├── refdeck/                  # The package (standard library only)
│   ├── __init__.py           # Package version (__version__)
│   ├── __main__.py           # `python -m refdeck`
│   ├── cli.py                # Main refdeck entry, subcommands, server lifecycle, UI
│   ├── clipboard.py          # Cross-platform clipboard helpers + non-mutating detector
│   ├── commands_config.py    # TOML parser, validator, shim installer, shell snippets
│   ├── config.py             # Defaults, limits, settings persistence, RefdeckConfig
│   ├── doctor.py             # `refdeck doctor` environment/storage/network checks
│   ├── extra_cli.py          # rdlist / rdclean / rdconfig / rdclip handlers
│   ├── multipart.py          # Streaming RFC 7578 multipart/form-data parser
│   ├── naming.py             # Smart filename classification & sanitization
│   ├── rename_cli.py         # `rdrename` handler
│   ├── security.py           # Token auth, Host/Origin/Fetch Metadata checks, headers
│   ├── server.py             # ThreadingHTTPServer endpoints and error mapping
│   ├── session.py            # Per-project active session tracking (0o600)
│   ├── storage.py            # Groups, naming, atomic commits, .gitignore/.ignore
│   ├── term.py               # Width/color-aware CLI output formatting
│   ├── uploader.py           # Binary/structural validation & safe ZIP extraction
│   └── web/                  # Static UI: index.html, app.js, style.css, theme.js
├── tests/                    # pytest suite (conftest.py holds shared helpers)
├── .github/                  # CI & release workflows, smoke test, issue/PR templates
├── commands.toml             # Default CLI command names and aliases (checkouts)
├── rdinit                    # Self-locating Termux/POSIX bootstrapper & launcher
├── pyproject.toml            # Packaging metadata (flit_core, zero runtime deps)
├── CHANGELOG.md              # Release notes
├── CONTRIBUTING.md           # Contributor guide
├── RELEASING.md              # Maintainer release procedure (Trusted Publishing)
├── SECURITY.md               # Vulnerability reporting policy
├── LICENSE                   # MIT License
└── README.md
```

### Development & Testing

```bash
git clone https://github.com/aditya4f/REFdeck.git
cd REFdeck
python3 -m venv .venv && source .venv/bin/activate   # Windows: .\.venv\Scripts\Activate.ps1
python -m pip install -e ".[dev]"                    # pytest + Pillow
python -m pytest
```

`tests/test_agent_discovery.py` checks `@` file discovery with the real `rg` (ripgrep) binary; those tests are skipped when `rg` is not on `PATH`, so install ripgrep to run them.

The full contributor setup (Termux, linting with `ruff`, packaging checks, the CI matrix and conventions) is in [CONTRIBUTING.md](https://github.com/aditya4f/REFdeck/blob/main/CONTRIBUTING.md).

### Contributing, Security & Changelog

- **Contributing**: bug reports, fixes and features are welcome through [Issues](https://github.com/aditya4f/REFdeck/issues) and pull requests. Start with [CONTRIBUTING.md](https://github.com/aditya4f/REFdeck/blob/main/CONTRIBUTING.md). Bug reports should include `refdeck version -v` and `refdeck doctor` output (with private paths removed).
- **Security**: report vulnerabilities privately as described in [SECURITY.md](https://github.com/aditya4f/REFdeck/blob/main/SECURITY.md), never in public issues.
- **Changelog**: see [CHANGELOG.md](https://github.com/aditya4f/REFdeck/blob/main/CHANGELOG.md) for what changed in each release.

### License

Released under the [MIT License](https://github.com/aditya4f/REFdeck/blob/main/LICENSE).
