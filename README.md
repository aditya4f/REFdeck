# REFdeck

**REFdeck** is a lightweight, security-focused, local-first CLI utility for uploading reference images, documents, vector diagrams, and ZIP reference bundles directly into a coding project.

It is built for developers working with terminal AI coding agents on **Termux / Android**, mobile browsers, **remote SSH sessions**, Linux, macOS, and Windows—where finding, naming, organizing, and sharing project reference paths should take seconds instead of manual file juggling.

---

## Why REFdeck Exists

When sharing screenshots, diagrams, specs, or logs with terminal AI coding agents:

1. Files sit in phone galleries, camera folders, or remote desktop downloads.
2. Manually moving assets into a repository risks accidental Git commits or broken relative paths.
3. Typing long filenames repeatedly slows down Termux and SSH workflows.

REFdeck streamlines the loop:

1. Run `refdeck` inside your project folder.
2. Open the local upload URL (or forwarded SSH port) in any mobile or desktop browser.
3. Select files from your gallery/camera, drop files, paste screenshots (`Ctrl+V`), or upload a ZIP bundle.
4. REFdeck validates actual file contents, saves them atomically under `refds/` (or your configured storage folder), keeps `.gitignore` up to date, prints paths in your terminal, and copies them to the clipboard when available.

REFdeck is a standalone local CLI tool—not a cloud service, database, account system, or agent plugin. Uploaded files stay completely on your machine without cloud transfers or background re-encoding.

---

## Features

- **Zero mandatory runtime dependencies**: Built on Python 3.10+ standard library modules (`http.server`, `argparse`, `zlib`, `xml.etree.ElementTree`, `zipfile`, `pathlib`, `secrets`, `hmac`) and packaged with `flit_core`. No FastAPI, Pydantic, Rust compilation, or Node build pipeline is required.
- **Multi-format support with binary/structural verification**:
  - Raster images: `PNG`, `JPG/JPEG`, `WEBP`, `GIF`, `BMP`
  - Vector & documents: sanitized `SVG`, structural `PDF`, strict UTF-8 `TXT` and `MD`
  - Reference bundles: safely bounded `ZIP` archive collections
- **Reference management**: List, filter by group, search by substring, sort (`newest`, `oldest`, `name`), preview safely inside the browser modal, rename inline (preserving verified extension), move between logical groups (`refds/<group>/...`), or delete cleanly.
- **Sequential & smart filename preservation**: When `rename_enabled` is `ON`, generic phone/screenshot names (`IMG_20261211_143012.jpg`, `Screenshot_...png`) receive the lowest available `refN.<ext>` slot while meaningful names (`desktop_ui.png`) are preserved. Deleting or renaming an older reference frees its `refN` slot without ever silently renaming other references.
- **Optional SHA-256 duplicate detection**: When `detect_duplicates` is `ON` (globally or per upload), exact content duplicates are detected before committing and the existing reference is returned instead of creating redundant copies.
- **Path-copying formats**: Copy or print paths as **absolute paths** (`abs`), **project-relative paths** (`rel`), or **Markdown links/images** (`md`) in both Web UI and CLI.
- **Session & storage resilience**: Tracks per-project active sessions in `0o600` session files, prevents accidental duplicate server instances (`--force` to override), auto-recovers stale session records, sweeps abandoned `.refdeck_tmp_*` staging files, and configures storage folder names (`storage_dir` / `-s`).
- **Mobile-first Web UI**: Native multi-file picker (**Choose Files**), camera capture (**Camera**), drag-and-drop, clipboard paste, optional group assignment, per-file upload queue with live progress/retry/cancel, safe preview modal, and synced Settings tab.
- **Built-in diagnostics (`refdeck doctor`)**: Checks Python runtime, `refdeck` packaging, project & storage permissions, `.gitignore`, clipboard tools, browser launcher availability, and active/stale sessions.
- **Centralized configurable CLI commands (`commands.toml`)**: Customize command names and aliases without editing Python source code.

---

## Supported File Formats

REFdeck determines file format from actual binary signatures and structural parsing—never from client filenames or HTTP `Content-Type` headers.

| Category | Formats | Verification & Safety Rules |
| --- | --- | --- |
| **Raster images** | `PNG` (`.png`), `JPEG/JPG` (`.jpg`), `WEBP` (`.webp`), `GIF` (`.gif`), `BMP` (`.bmp`) | Signature check, dimension bounds (`16384x16384`), pixel cap (`90,000,000` MP total, supporting modern 48–64 MP phone photos), PNG chunk CRC & bounded `zlib` scanline streaming, JPEG marker framing, WEBP `VP8`/`VP8L`/`VP8X`/`ANMF` checks, GIF block/frame limits, DIB checks. Optional Pillow pass (`pip install ".[pillow]"`) turns `DecompressionBombWarning` into rejection. |
| **Vector graphics** | `SVG` (`.svg`) | Size cap (`2 MB` default), well-formed UTF-8 XML root `<svg>` (up to `10,000` elements), rejects `<!DOCTYPE>` / `<!ENTITY>` (XXE protection), `<script>`, `<foreignObject>`, `on*` event attributes, `javascript:` / `vbscript:` / active `data:` URIs, and external `http(s):` CSS `url(...)` references. |
| **Documents** | `PDF` (`.pdf`), `TXT` (`.txt`), `MD` (`.md`) | PDF validates `%PDF-1.` / `%PDF-2.` header, rejects active `/JavaScript` / `/JS` / `/Launch` / `/RichMedia` / `/EmbeddedFile` tags, verifies `%%EOF` trailer and stream bounds. TXT/MD enforce strict UTF-8 decoding with control/NUL-byte rejection. |
| **ZIP collections** | `ZIP` (`.zip`) | Validates each entry conservatively without shell extraction or nested directories: rejects encrypted archives, ZIP symlinks, traversal/absolute entry paths, `compress_size == 0` anomalies, nested ZIPs, > `25` entries, > single-file limit, or > `50 MB` cumulative decompressed payload; validates every extracted member independently before atomic commit. Non-ZIP archives (`RAR`, `7Z`, `TAR`, `GZIP`, `BZIP2`, `XZ`, `ZSTD`, `CAB`) are explicitly rejected (`415`). |

---

## Installation & Global Usage

Requires **Python 3.10+** (tested through Python 3.14).

### Global or User-Level Installation (`pip`)

```bash
git clone https://github.com/aditya4f/REFdeck REFdeck
cd REFdeck
python -m pip install --user .
```

Or install editably inside a virtual environment:

```bash
python -m pip install -e .
```

Optional strict Pillow verification backend:

```bash
python -m pip install ".[pillow]"
```

After installation, Python registers console scripts (`refdeck`, `rdrename`, `rdlist`, `rdclean`, `rdconfig`, `rdclip`) in your scripts directory:

- **Linux / macOS / Termux user install**: `~/.local/bin` or `$PREFIX/bin`
- **Windows**: `<PythonRoot>\Scripts` or `%APPDATA%\Python\Python3XX\Scripts`

All CLI subcommands can also run through the single `refdeck` entry point (for example `refdeck list`, `refdeck status`, `refdeck doctor`).

---

### Termux / Android Setup (Primary Target)

Install Python and optional Termux API utilities:

```bash
pkg update
pkg install python termux-api
termux-setup-storage
```

Clone and bootstrap with `rdinit` (automatically creates/repairs `.venv`, falls back to direct Python mode if `venv` is unavailable, installs REFdeck, and links commands into `$PREFIX/bin` or `~/.local/bin`):

```bash
git clone https://github.com/aditya4f/REFdeck REFdeck
./REFdeck/rdinit --install-only
```

Then run inside any project folder:

```bash
cd ~/projects/my-app
refdeck
```

When `termux-open-url` and `termux-clipboard-set` are installed, REFdeck attempts to launch the mobile browser and copy uploaded paths automatically. You can verify Android setup anytime with:

```bash
refdeck doctor
```

Notes for Termux / Android:

- Avoid relying on `/sdcard` symlinks if Android scoped storage restricts permissions; running inside `$HOME` (`~/projects/...`) is recommended.
- Some Android browsers (such as Brave or Chrome) treat `http://127.0.0.1:PORT/?token=...` as a fresh top-level navigation with `Sec-Fetch-Site: none`; REFdeck allows initial GET navigation cleanly while enforcing strict same-origin Fetch Metadata checks on all API calls.

### Linux and macOS Setup

```bash
git clone https://github.com/aditya4f/REFdeck REFdeck
cd REFdeck
python3 -m pip install --user .
```

Or bootstrap with `./REFdeck/rdinit --install-only` to isolate packages inside `REFdeck/.venv` and symlink executables into `~/.local/bin`.

### Windows Setup

Using PowerShell or Command Prompt (Python 3.10+ on `PATH`):

```powershell
git clone https://github.com/aditya4f/REFdeck REFdeck
cd REFdeck
py -m pip install --user .
```

Ensure `<PythonRoot>\Scripts` (or `%APPDATA%\Python\Python3XX\Scripts`) is on `PATH`, then launch from any project folder:

```powershell
cd C:\Projects\my-app
refdeck
```

`rdinit` is a POSIX `sh` script; on Windows, use `pip install` and `refdeck config commands --install` (`rdconfig commands --install`) to install `.cmd` wrappers.

> **Verification note on platforms**: Automated `pytest` verification ran on Linux ARM64 (Python 3.14.4 with Pillow, plus mocked missing-Pillow and missing-hardlink runs) and native Termux Python 3.14.10. Native Windows desktop CMD/PowerShell, macOS desktop hardware, and live interactive touch gestures on physical Android browsers were not executed directly in this environment; Windows path/process/clipboard/shim behaviors are exercised via unit tests with mocks.

### Remote SSH Usage

Run REFdeck bound to remote localhost only (`127.0.0.1`) and forward the chosen port over SSH:

```bash
# On remote host inside your project:
refdeck --no-browser --port 8765

# In a local terminal:
ssh -L 8765:127.0.0.1:8765 user@remote-host
```

Open the printed `http://127.0.0.1:8765/?token=...` URL in your local browser. REFdeck automatically skips browser launch when `SSH_CONNECTION`, `SSH_CLIENT`, or `SSH_TTY` is set.

---

## CLI Commands

Every command respects `NO_COLOR`, `TERM=dumb`, narrow terminal widths, and suppresses tracebacks unless `-v` / `--verbose` is passed.

### Core `refdeck` Subcommands

```bash
refdeck [serve] [-p PORT] [-d DIR] [-s NAME] [--no-browser] [--force] [-v] [-V]
```

Starts the upload server bound to `127.0.0.1`. Blocks starting a second instance for the same project unless `--force` is passed.

Examples:

```bash
refdeck                         # Start in current directory, auto-assign port
refdeck --port 8765 --no-browser
refdeck -d ~/app -s assets      # Serve custom directory and 'assets/' storage folder
refdeck version -v              # Show version, Python version, and platform
```

#### `refdeck status`

Show project path, storage folder count, and active (or auto-cleaned stale) server state.

```bash
refdeck status
refdeck status --json
refdeck status -d ~/my-project -s refds -v
```

#### `refdeck open`

Re-open an active running server session's authenticated upload URL in the browser.

```bash
refdeck open
refdeck open -d ~/my-project
```

#### `refdeck doctor`

Diagnose Python version, installation/packaging, project directory writability, storage permissions, abandoned temps, `.gitignore`, clipboard backend, browser launcher, and server session records. Exits `0` if healthy or `1` if any `fail` check occurs.

```bash
refdeck doctor
refdeck doctor --json
refdeck doctor -d ~/my-project -s refds -v
```

#### `refdeck list` (alias command: `rdlist`)

List managed references with group filtering, search, sorting, JSON output, or raw path formatting.

```bash
refdeck list
refdeck list --group ui --search login --sort newest
refdeck list --paths             # Absolute paths, one per line
refdeck list --relative          # Project-relative paths (e.g. refds/ui/ref1.png)
refdeck list --markdown          # Markdown links/images (e.g. ![ref1](refds/ui/ref1.png))
refdeck list --json              # Full JSON metadata including ref_key, group, format, markdown
```

Flags: `-d/--directory`, `-s/--storage`, `-g/--group`, `-q/--search`, `--sort {default,newest,oldest,name}`, `--paths`, `--relative`, `--markdown`, `--json`, `-v/--verbose`, `-V/--version`.

#### `refdeck clip` (alias command: `rdclip`)

Copy reference paths for newest, named (`name` or `group/name`), or all files (`-a/--all`) in `abs`, `rel`, or `md` format. Always prints formatted paths as fallback if clipboard fails.

```bash
refdeck clip                     # Copy newest reference absolute path
refdeck clip ref1.png ui/flow.png
refdeck clip --all --relative    # Copy all project-relative paths
refdeck clip ref1.png --format md
refdeck clip --markdown --group docs --all
```

Flags: `[FILENAMES...]`, `-a/--all`, `-g/--group`, `--format {abs,rel,md}`, `--relative`, `--markdown`, `-d/--directory`, `-s/--storage`, `-v/--verbose`, `-V/--version`.

#### `refdeck clean` (alias command: `rdclean`)

Safely delete named references (`ref1.png` or `ui/ref1.png`), references older than a duration (`30m`, `24h`, `7d`, `2w`), abandoned temporary staging files (`--temps`), or all managed references (`-a/--all`) inside the project storage folder. Bulk deletions require confirmation unless `-y/--yes` is supplied.

```bash
refdeck clean ref2.png ui/old.png
refdeck clean --older-than 7d -y
refdeck clean --older-than 24h --group drafts -y
refdeck clean --temps            # Sweep orphaned .refdeck_tmp_* fragments
refdeck clean --all -y
```

Flags: `[FILENAMES...]`, `-a/--all`, `--older-than DURATION`, `--temps`, `-g/--group`, `-y/--yes`, `-d/--directory`, `-s/--storage`, `-v/--verbose`, `-V/--version`.

#### `refdeck rename` (alias command: `rdrename`)

View or toggle smart filename preservation (`ON` keeps meaningful stems like `desktop_ui` while mapping random camera names to `refN`; `OFF` preserves all sanitized client filenames).

```bash
refdeck rename status
refdeck rename ON
refdeck rename OFF
```

#### `refdeck config` (alias command: `rdconfig`)

Inspect or persist global REFdeck settings and manage `commands.toml` command wrappers/aliases.

```bash
refdeck config show
refdeck config set max_file_size_mb 25
refdeck config set storage_dir refs
refdeck config set detect_duplicates ON
refdeck config reset
refdeck config commands
refdeck config commands --install
```

Available settings keys:

| Key | Type / Bounds | Default | Description |
| --- | --- | --- | --- |
| `rename_enabled` | Boolean (`ON`/`OFF`) | `ON` | Auto-number generic names as `refN`; keep meaningful names |
| `detect_duplicates` | Boolean (`ON`/`OFF`) | `OFF` | Skip saving duplicate files matching an existing SHA-256 hash |
| `auto_clipboard` | Boolean (`ON`/`OFF`) | `ON` | Copy uploaded/updated absolute paths automatically during sessions |
| `auto_gitignore` | Boolean (`ON`/`OFF`) | `ON` | Ensure `<storage_dir>/` is listed in `.gitignore` on startup |
| `open_browser_default` | Boolean (`ON`/`OFF`) | `ON` | Automatically attempt browser launch when starting server |
| `storage_dir` | Folder name (`^[A-Za-z0-9._-]{1,48}$`) | `refds` | Default project storage directory name |
| `max_file_size_mb` | Integer (`1`–`100`) | `15` | Per-file upload cap in MB |
| `max_files_per_request` | Integer (`1`–`50`) | `20` | Maximum files accepted per upload batch |

#### `rdinit` Options (POSIX / Termux Bootstrapper)

- `--install-only`, `--setup`: Install package into `.venv` (or direct mode) and create PATH symlinks without starting a server.
- `--reinstall`: Force reinstall inside `.venv`.
- `--update`: Upgrade REFdeck and build tooling (`flit_core`).
- `--direct`: Skip creating `.venv` and invoke Python directly with `PYTHONPATH`.
- `--run`: Launch `refdeck` even when called directly inside the REFdeck repo directory.
- `--help`, `-h`: Show `rdinit` usage. All unrecognized options and subcommands pass through to `refdeck`.

---

## Customizing CLI Commands (`commands.toml`)

User-facing CLI names (`refdeck`, `rdrename`, `rdlist`, `rdclean`, `rdconfig`, `rdclip`) and extra aliases are declared in `commands.toml` cleanly decoupled from Python functions:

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

Resolution order:

1. `REFDECK_COMMANDS_FILE` environment variable (if set)
2. User config file: `~/.config/refdeck/commands.toml` (POSIX/Termux) or `%APPDATA%\refdeck\commands.toml` (Windows)
3. Repository `commands.toml` (when running from checkout / `rdinit`)

All names must match `^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$`, avoid reserved Windows device names (`CON`, `PRN`, `NUL`, `COM1`–`COM9`, `LPT1`–`LPT9`) and executable suffixes (`.exe`, `.bat`, `.cmd`, `.ps1`, `.sh`, `.py`), and be unique across `[commands]` and `[aliases]`.

Install wrapper scripts or generate interactive shell snippets without modifying source code:

```bash
refdeck config commands --install
refdeck config commands --shell bash        # also supports: zsh, termux, powershell, cmd
```

Wrapper scripts work across subshells and scripts; shell snippets define interactive `alias` / `function` / `doskey` bindings inside the current shell session.

---

## Web Interface & Reference Workflow

1. Open the printed `http://127.0.0.1:PORT/?token=...` URL (or paste the session token if prompted).
2. Optionally type or select a **Group** (e.g. `ui`, `docs`, `api`; leave blank for root `refds/`).
3. Add files using **Choose Files**, **Camera** (back-facing capture on supported mobile browsers), drag-and-drop, or clipboard paste (`Ctrl+V`).
4. Each queued item uploads individually in **Upload Queue** with a progress bar, **Cancel** button while sending, and **Retry** button if aborted or rejected.
5. In **Saved References**:
   - Filter with the **Search filename...** input, **Filter by group** dropdown, and **Newest** / **Oldest** / **Filename** sort selector.
   - Click a card or **Preview** to inspect images/SVGs via safe Blob URLs, UTF-8 text/Markdown (bounded preview up to `256 KB`), or download PDF blobs directly.
   - Click **Abs**, **Rel**, or **MD** to copy the chosen path format (or **Copy All Paths**).
   - Click **Rename** to change the filename stem while keeping its verified extension, **Move** to switch groups (preserving extension and preventing overwrites), or **Delete** to remove it cleanly.
6. Switch to **Settings** (`Session Behavior`) to toggle **Smart Rename**, **Duplicate Check (SHA-256)**, **Auto Clipboard**, **Auto .gitignore**, **Auto-Open Browser**, **Storage Folder**, or request limits—synced directly to your user config file.

---

## Storage & Session Lifecycle

When run in `my-project/`:

```text
my-project/
├── .gitignore            # `<storage_dir>/` appended safely on startup
└── refds/                # or configured storage folder name
    ├── ref1.png          # root ("default") references
    ├── architecture.md
    └── ui/               # optional single-level group folder
        ├── ref1.jpg
        └── login_flow.png
```

- Sequential filenames use the lowest available positive integer inside the target folder (`ref1`, `ref2`, ...) without ever renaming existing references when others are deleted or moved.
- Temporary `.refdeck_tmp_*` staging files are written with restrictive permissions (`0o600` on POSIX), validated completely before atomic commit (`os.replace` / `os.link`), and orphaned temps older than `1 hour` are cleaned automatically (`refdeck clean --temps` clears them immediately).
- Active server sessions record metadata (`pid`, `host`, `port`, `url`, `project_dir`, `storage_dir`) inside `0o600` JSON files under your user config `sessions/` directory. REFdeck checks both process liveness and TCP reachability to auto-clean stale session files after crashes or forced kills.

---

## Clipboard & Browser Behavior

- **Clipboard priority**:
  - Termux: `termux-clipboard-set`
  - Linux: `wl-copy`, `xclip`, `xsel`
  - macOS: `pbcopy`
  - Windows: `clip.exe` (UTF-16LE) with PowerShell `Set-Clipboard` fallback
  - Clipboard failure never aborts uploads or CLI commands; paths always print to stdout as fallback.
- **Browser launch**: Uses `termux-open-url` first when available on Termux, then Python `webbrowser.open`. Skipped when `--no-browser` is set, `open_browser_default` is `OFF`, or an SSH session environment variable is detected.

---

## Security Protections

- **Network isolation**: Binds exclusively to `127.0.0.1` (`SO_REUSEADDR` on POSIX, `SO_EXCLUSIVEADDRUSE` on Windows). Host header checks prevent DNS rebinding.
- **Token & log hygiene**: Fresh 256-bit `secrets.token_urlsafe(32)` token generated per session, compared in constant time via `hmac.compare_digest`. HTTP request logs are suppressed to prevent tokens from printing to stdout, and `Referrer-Policy: no-referrer` prevents referrer leaks.
- **CSRF & Fetch Metadata**: `/api/*` endpoints require valid `X-REFdeck-Token` (or `Authorization: Bearer ...`) plus matching localhost `Origin` / `Referer` and `Sec-Fetch-Site: same-origin`, while top-level `GET /` navigation accommodates mobile browser headers (`Sec-Fetch-Site: none`).
- **Response headers**: `X-Content-Type-Options: nosniff`, `X-Frame-Options: DENY`, strict `Content-Security-Policy` (`default-src 'none'`, `img-src 'self' blob:`, etc.), and `Content-Security-Policy: sandbox` + `X-Content-Type-Options: nosniff` on `/api/references/content` downloads/previews.
- **Content & archive bomb protection**: Bounded streaming multipart parsing (`64 KB` chunks), total request limit (`max_files * max_file_size + 2 MB`), bounded concurrent upload semaphore (`4` slots), `60s` socket timeouts, strict SVG script/XXE filtering, bounded PDF inspection, raster decompression-bomb guards, and bounded ZIP validation without symlinks, encrypted entries, nested archives, or traversal escapes.
- **Filesystem containment**: Rejects `../`, null bytes, reserved Windows names, deep paths, and symlinks inside storage. Uses `O_DIRECTORY | O_NOFOLLOW` descriptor checks on POSIX and atomic exclusive file creation (`O_CREAT | O_EXCL`).

---

## Troubleshooting

Run `refdeck doctor` first to pinpoint environment, storage, clipboard, or browser issues automatically.

- **`Auth required` in browser**: Open the full `http://127.0.0.1:PORT/?token=...` URL printed at startup or paste the token manually in **Session Token Required**.
- **Duplicate server warning on startup**: Another `refdeck` instance is already active for that project. Run `refdeck open` to open its URL, `refdeck status` to inspect, or `refdeck --force` to launch an additional instance.
- **`Cross-site fetch metadata rejected` or `Invalid Host header`**: Access the server directly at `http://127.0.0.1:<PORT>` matching the printed port without embedding in another page or reverse proxy hostname.
- **Port conflict (`EADDRINUSE`)**: Omit `--port` for automatic ephemeral port assignment or pick another port via `--port <PORT>`.
- **Termux clipboard unavailable**: Install `termux-api` (`pkg install termux-api`) and ensure the Termux:API Android companion app has permission. Paths always still appear in the terminal and web UI.
- **Read-only `.gitignore`**: REFdeck prints a warning and continues startup cleanly; add `refds/` (or `<storage_dir>/`) manually to `.gitignore`.
- **Broken or foreign `.venv` in Termux**: Run `./REFdeck/rdinit --reinstall` (or `./REFdeck/rdinit --direct` if Python `venv` is unavailable).

---

## Development & Contributing

Install dev dependencies (`pytest>=8.0.0`, optionally Pillow) and run the test suite:

```bash
python -m pip install -e ".[dev,pillow]"
python -m pytest -v
```

Contributions are welcome via issues and pull requests:

1. Keep runtime dependencies zero (`dependencies = []` in `pyproject.toml`).
2. Keep security checks and storage containment strict across all platforms.
3. Add or update unit tests under `tests/` and verify `pytest -v` passes completely before submitting.

### Project Structure

```text
REFdeck/
├── commands.toml
├── LICENSE
├── pyproject.toml
├── rdinit
├── README.md
└── refdeck/
    ├── __init__.py
    ├── cli.py
    ├── clipboard.py
    ├── commands_config.py
    ├── config.py
    ├── doctor.py
    ├── extra_cli.py
    ├── multipart.py
    ├── naming.py
    ├── rename_cli.py
    ├── security.py
    ├── server.py
    ├── session.py
    ├── storage.py
    ├── term.py
    ├── uploader.py
    └── web/
        ├── app.js
        ├── index.html
        └── style.css
```

## License

Released under the [MIT License](LICENSE).
