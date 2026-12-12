# REFdeck

**REFdeck** is a lightweight, security-focused, local-first CLI utility for uploading reference images directly into a coding project's `refds/` folder.

It is designed for developers working with terminal AI coding agents on **Termux / Android**, mobile devices, **remote SSH sessions**, Windows, macOS, and Linux desktops where finding, transferring, naming, and pasting screenshot paths is repetitive.

---

## Why REFdeck Exists

When sharing visual references with terminal AI coding agents:

1. Screenshots live in mobile galleries or remote desktop download folders.
2. Manually copying images into a repository risks accidental Git commits and messy filenames.
3. Typing or locating full paths slows down mobile and SSH workflows.

REFdeck handles the workflow with one command:

1. Run `refdeck` inside your project folder.
2. Open the local upload URL (or SSH-forwarded port) in any browser.
3. Pick screenshots from your gallery, drop files, or paste images.
4. REFdeck validates the image bytes, saves them into `refds/`, updates `.gitignore`, prints the absolute paths in your terminal, and copies them to the system clipboard when available.

REFdeck is a standalone CLI tool—not a cloud app, MCP dependency, or agent-specific plugin. Original image bytes are preserved without cloud transfers or automatic re-encoding.

---

## Features

- **Zero mandatory runtime dependencies**: Built on Python 3.10+ standard library modules (`http.server`, `argparse`, `zlib`, `pathlib`, `secrets`, `hmac`, `tomllib`/pure-Python fallback) and `flit_core` packaging—no FastAPI, Pydantic, Rust compilation, or Node build pipeline required.
- **Sequential & smart automatic naming**: Saves camera/random filenames (`IMG_20261211_143012.jpg`, `Screenshot_2026-12-11.png`) as `ref1.jpg`, `ref2.png`, reusing freed `refN` slots cleanly without ever renaming existing files. Meaningful filenames like `desktop_ui.png` can be preserved when `rdrename` is `ON`.
- **Web UI inline renaming**: Rename uploaded references directly from the active web session while preserving original validated extensions, blocking duplicates, and immediately printing updated absolute paths.
- **Clean mobile-first interface**: Unified `Uploads` and `Settings` views with light/dark theme toggle, gallery picker, multi-file drag-and-drop, progress bar, path copy controls, rename, delete, and live CLI command settings.
- **Centralized configurable CLI commands (`commands.toml`)**: Customize command names and aliases without modifying Python source code, with validation and collision checks across all platforms.
- **Cross-platform global installation**: Install globally with `pip` across Windows, Linux, macOS, and Termux, or bootstrap with `rdinit` on POSIX/Termux.
- **Hardened security**: Localhost-only binding (`127.0.0.1`), 256-bit session tokens, Host/Origin/Fetch-Metadata CSRF protections, explicit archive rejection (ZIP/RAR/7Z/TAR/GZIP/BZ2/XZ), decompression-bomb protection, and symlink-safe filesystem containment.

---

## Supported Image Formats

Format detection uses binary file signatures and structural validation rather than client filenames or declared MIME types:

- **PNG** (`.png`) — Chunk CRC verification, IHDR dimension checks, bounded `zlib` scanline streaming
- **JPEG / JPG** (`.jpg`) — Marker framing, SOF dimension checks, scan/EOI verification
- **WEBP** (`.webp`) — RIFF container, VP8/VP8L/VP8X dimensions, bounded animated `ANMF` frames
- **GIF** (`.gif`) — GIF87a/89a blocks, per-frame and cumulative animation pixel limits
- **BMP** (`.bmp`) — DIB header, plane/bit-depth checks, uncompressed payload verification

If `pillow` is optionally installed (`pip install ".[pillow]"`), REFdeck runs an additional strict Pillow decode pass with `DecompressionBombWarning` promoted to a hard failure.

> **Excluded formats**: SVG is rejected to avoid active XML/script payloads. Archive formats (`ZIP`, `RAR`, `7Z`, `TAR`, `GZIP`, `BZIP2`, `XZ`, `ZSTD`, `CAB`) are explicitly rejected (`415`) and never extracted.

---

## Installation & Global Usage

Requires **Python 3.10+**.

### Global or User-Level Installation (`pip`)

From a local clone (all platforms: Windows, Linux, macOS, Termux):

```bash
git clone https://github.com/aditya4f/REFdeck REFdeck
cd REFdeck
python -m pip install --user .
```

Or install into a virtual environment / `pipx`, or install editably for development:

```bash
python -m pip install -e .
```

After installation, the default console scripts (`refdeck`, `rdrename`, `rdlist`, `rdclean`, `rdconfig`, `rdclip`) are added to your Python scripts/bin directory:

- **Linux / macOS / Termux user install**: `~/.local/bin` (or `$PREFIX/bin` inside Termux)
- **Windows Python**: `<PythonRoot>\Scripts` or `%APPDATA%\Python\Python3XX\Scripts`

Optional Pillow extra:

```bash
python -m pip install ".[pillow]"
```

### Termux / Android Setup

```bash
pkg update
pkg install python termux-api
termux-setup-storage
```

Clone and bootstrap using `rdinit` (automatically creates/repairs `.venv` or falls back directly to Python if `venv` is unavailable, installs REFdeck, and links commands into `$PREFIX/bin` or `~/.local/bin`):

```bash
git clone https://github.com/aditya4f/REFdeck REFdeck
./REFdeck/rdinit --install-only
```

Then run `rdinit` or `refdeck` inside any Termux project directory:

```bash
cd ~/projects/my-app
refdeck
```

If `termux-open-url` and `termux-clipboard-set` (from `termux-api`) are installed, REFdeck opens the browser and copies uploaded paths automatically.

### Windows Setup

Using PowerShell or Command Prompt (Python 3.10+ installed and checked on `PATH`):

```powershell
git clone https://github.com/aditya4f/REFdeck REFdeck
cd REFdeck
py -m pip install --user .
```

Verify the `Scripts` directory is on your Windows `PATH`, then launch from any project folder:

```powershell
cd C:\Projects\my-app
refdeck
```

Windows clipboard copies use UTF-16LE `clip.exe` with automatic PowerShell `Set-Clipboard` fallback. Note that `rdinit` is a POSIX `sh` bootstrapper; on Windows, use `pip install` and `rdconfig commands --install` directly.

### Linux and macOS Setup

```bash
git clone https://github.com/aditya4f/REFdeck REFdeck
cd REFdeck
python3 -m pip install --user .
```

Or use `./REFdeck/rdinit --install-only` to isolate dependencies inside `REFdeck/.venv` and symlink commands into `~/.local/bin`.

### Remote SSH Usage

Bind REFdeck safely on the remote host (`127.0.0.1` only) with `--no-browser` and port forwarding:

```bash
# On remote host inside your project:
refdeck --no-browser --port 8765

# In another terminal on your local machine:
ssh -L 8765:127.0.0.1:8765 user@remote-host
```

Open the printed `http://127.0.0.1:8765/?token=...` URL in your local browser. Never bind REFdeck publicly (`0.0.0.0`).

---

## Storage Structure

When run inside `my-project/`:

```text
my-project/
├── .gitignore       # `refds/` added automatically unless disabled
└── refds/
    ├── ref1.png
    ├── ref2.jpg
    └── desktop_ui.png
```

- Sequential uploads take the lowest unused positive integer (`ref1`, `ref2`, ...).
- Existing files are **never silently renamed** when another image is deleted or renamed.
- Deleting or renaming `ref2.png` frees slot `2` for the next sequential upload (`ref2.<ext>`) while keeping `ref3.png` untouched.

---

## CLI Commands

| Default Command | Purpose |
| --- | --- |
| `refdeck` | Start local upload server in current project (`-p/--port`, `-d/--directory`, `--no-browser`, `-v/--verbose`, `-V/--version`) |
| `rdrename [ON\|OFF]` | Toggle smart filename preservation (`ON` keeps meaningful names like `desktop_ui.png`; `OFF` preserves all sanitized names; `-v/--verbose`) |
| `rdlist [--paths] [--json]` | List saved images inside `refds/` (`--paths` outputs raw absolute paths; `-v/--verbose`) |
| `rdclip [FILENAMES...] [--all]` | Copy newest, named, or all `refds/` paths to the system clipboard (`-v/--verbose`) |
| `rdclean [FILENAMES...] [-a] [-y]` | Safely delete named or all REFdeck-managed files inside `refds/` (`-v/--verbose`) |
| `rdconfig [show\|set\|reset\|commands]` | View or update persistent settings (`max_file_size_mb`, `auto_clipboard`, etc.) and CLI command names (`-v/--verbose`) |

All commands respect `NO_COLOR` / `TERM=dumb`, adapt layout cleanly for narrow mobile terminals, and hide stack traces unless `-v` / `--verbose` is passed.

### Uploading & Renaming Images

1. Run `refdeck` in your project root and open the upload URL in your browser.
2. Select files via **Choose Images**, drag-and-drop, or paste (`Ctrl+V`).
3. New image paths are printed immediately in the terminal and listed under **Uploaded References**.
4. Click **Rename** on any uploaded item, edit the filename stem (the original validated extension badge `.png`, `.jpg`, `.webp`, `.gif`, or `.bmp` is preserved automatically), and click **Save**.
   - Duplicate names (exact or case-insensitive) return `409 Conflict` without overwriting existing files.
   - Invalid characters, path traversal (`../`, `/`, `\`), reserved Windows device names (`CON`, `NUL`, etc.), and extension changes are rejected (`400`).
   - Subsequent uploads and `rdlist`/`rdclip`/`rdclean` commands use the new filename immediately.

---

## Customizing CLI Commands (`commands.toml`)

User-facing CLI command names and extra aliases are centralized in `commands.toml` and decoupled from internal Python functions:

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

### Precedence & Validation

REFdeck loads command configuration from:

1. `REFDECK_COMMANDS_FILE` environment variable (if set)
2. User override file:
   - Linux / macOS / Termux: `~/.config/refdeck/commands.toml`
   - Windows: `%APPDATA%\refdeck\commands.toml`
3. Repository `commands.toml` (when running from a checkout or via `rdinit`)

All command names and aliases must contain only ASCII letters, digits, `.`, `_`, or `-`, start with a letter or digit, avoid shell suffixes (`.sh`, `.bat`, `.cmd`, `.exe`, `.ps1`, `.py`), avoid Windows reserved device names, and have zero collisions across `[commands]` and `[aliases]` (checked case-insensitively).

### Installing Custom Command Wrappers & Shell Aliases

After editing your user `commands.toml` (no source-code edits needed):

```bash
rdconfig commands                   # Inspect active command mappings
rdconfig commands --install         # Generate wrapper executables in your bin/Scripts folder
```

If you prefer shell-native aliases/functions instead of wrapper scripts, generate snippets for your shell:

- **Bash / Termux** (`~/.bashrc`):
  ```bash
  rdconfig commands --shell bash >> ~/.bashrc
  ```
- **Zsh** (`~/.zshrc`):
  ```bash
  rdconfig commands --shell zsh >> ~/.zshrc
  ```
- **PowerShell** (`$PROFILE`):
  ```powershell
  rdconfig commands --shell powershell
  ```
- **Windows CMD** (`doskey` macros):
  ```cmd
  rdconfig commands --shell cmd
  ```

Wrapper scripts (`sh` on POSIX/Termux, `.cmd` on Windows) work across subshells and scripts automatically without modifying interactive shell rc files, whereas `alias` / `function` / `doskey` entries only exist in interactive shell sessions where loaded.

---

## Security Model

- **Localhost isolation**: Server binds exclusively to `127.0.0.1`. Host header checks reject non-local hostnames (DNS rebinding protection).
- **Per-session token authentication**: Generates a fresh 256-bit `secrets.token_urlsafe(32)` token on startup, compares tokens in constant time (`hmac.compare_digest`), suppresses HTTP access logs so tokens do not leak to stdout, and sets `Referrer-Policy: no-referrer`.
- **CSRF & Fetch Metadata validation**: Browser-based `/api/*` endpoints enforce exact localhost `Origin`, `Referer`, and `Sec-Fetch-Site: same-origin` checks across all HTTP methods while allowing legitimate top-level navigation to `/` (including Android/Brave `Sec-Fetch-Site: none`).
- **Decompression & archive bomb protection**:
  - Rejects archives (`ZIP`, `RAR`, `7Z`, `TAR`, `GZIP`, `BZIP2`, `XZ`, `ZSTD`, `CAB`) by magic signature without extraction.
  - Enforces total request payload bounds, per-file byte limits (`15 MB` default, configurable `1`–`100 MB`), max files per request (`20` default), bounded concurrent upload slots (`4`), request socket timeouts (`60s`), `16384x16384` max dimensions, and `40_000_000` max pixel bounds.
  - Streams PNG `IDAT` `zlib` decompression in `64 KB` slices (aborting immediately if output exceeds expected scanline bytes), bounds PNG chunk counts (`4096`), bounds animated GIF/WEBP cumulative frames (`1000`) and pixels, and treats Pillow `DecompressionBombWarning` as a hard error when Pillow is installed.
- **Filesystem containment**: Rejects `../`, path separators, null bytes, Windows reserved device names, and symlinks inside `refds/`. Uses `O_DIRECTORY | O_NOFOLLOW` directory descriptors on POSIX, exclusive file creation (`O_CREAT | O_EXCL`), and non-overwriting atomic rename checks.

---

## Limitations & Tested Platforms

- **Single local session scope (v0.1)**: No background daemon, no user accounts, no cloud hosting, no image format conversion, and no SVG upload support.
- **Verified environments**: The full automated `pytest` suite runs on **Linux ARM64 (Python 3.14.4 with Pillow)**—including tests explicitly simulating missing `Pillow` and missing `os.link`—and CLI installation/invocation (`rdinit`, `refdeck`, `rdrename`, `rdconfig`) was verified in **Termux Python 3.14.10**.
- **Unverified interactively**: Native Windows CMD/PowerShell desktop execution, macOS desktop execution, and interactive Android touch gestures in mobile Chromium/Brave were not executed directly on Windows/macOS/phone UI hardware here (Windows path/config/wrapper/clipboard behaviors are covered via unit tests using mocks).

---

## Troubleshooting

- **`Auth required` in browser**: Make sure you opened the complete `http://127.0.0.1:PORT/?token=...` URL printed when `refdeck` started, or paste the token manually into the unlock form. Tokens expire when the server exits.
- **`Cross-site fetch metadata rejected` or `Invalid Host header`**: Access REFdeck strictly via `http://127.0.0.1:<PORT>` (matching the bound port). Do not proxy through another hostname or embed it in an `iframe`.
- **Clipboard does not auto-copy**: Install `termux-api` + `termux-clipboard-set` on Termux, or `wl-copy`/`xclip`/`xsel` on Linux. Clipboard failure never prevents saving files; paths are always printed in the terminal.
- **Read-only `.gitignore`**: REFdeck warns in the terminal and continues starting without error. Add `refds/` to `.gitignore` manually.
- **`commands.toml` error on startup**: Run `rdconfig commands` to see the exact validation message (such as duplicate command names or reserved names) and fix your `commands.toml`.

---

## Development & Testing

Install test dependencies (`pytest>=8.0.0`) inside your virtual environment:

```bash
python -m pip install -e ".[dev]"
pytest -v
```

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
    ├── extra_cli.py
    ├── multipart.py
    ├── naming.py
    ├── rename_cli.py
    ├── security.py
    ├── server.py
    ├── storage.py
    ├── term.py
    ├── uploader.py
    └── web/
        ├── app.js
        ├── index.html
        └── style.css
```
