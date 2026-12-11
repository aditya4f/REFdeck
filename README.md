# REFdeck

**REFdeck** is a lightweight, security-focused, local-first CLI tool for uploading reference images directly into a project's `refds/` directory.

It is built for developers working with AI coding agents in **Termux on Android**, mobile environments, **remote SSH sessions**, and headless Linux setups where moving screenshots out of phone galleries or local downloads into a coding workspace is tedious.

---

## Why REFdeck Exists

When working with terminal-based AI coding agents on a phone or over SSH, sharing a screenshot usually means:

1. Finding the file buried in Android's `/sdcard/Pictures/Screenshots/` or your local desktop downloads.
2. Copying or `scp`-ing it into your repository manually.
3. Remembering to keep it out of Git commits.
4. Typing or copying the long file path into your AI agent prompt.

REFdeck replaces all of that with one command:

1. Run `refdeck` inside your project directory.
2. Open the local URL (or forwarded SSH URL) in your browser.
3. Pick screenshots from your device gallery or drag and drop them.
4. REFdeck validates the images, saves them sequentially into `refds/` (`ref1.png`, `ref2.jpg`, ...), ensures `refds/` is in `.gitignore`, prints the absolute file paths in your terminal, and copies them to your clipboard when supported.

REFdeck is a standalone CLI utility—not an agent-specific plugin, cloud service, or MCP server. It preserves your original image bytes without re-encoding or external network calls.

---

## Features

- **Zero runtime dependencies on Android/Termux**: Built entirely on Python's standard library (`http.server`, `argparse`, `zlib`, `pathlib`, `secrets`, `hmac`) with `flit_core` packaging—no FastAPI, Pydantic, `pydantic-core`, Rust/maturin, or C compilation required.
- **Zero-config startup**: Detects the current project directory, creates `refds/`, and adds `refds/` to `.gitignore`.
- **Smart filename handling (`rdrename ON/OFF`)**: When `rdrename` is `ON` (default), random or generic names (`IMG_20261211_143012.jpg`, `Screenshot_2026-12-11.png`, `a8f3d91c.webp`) are renamed to sequential `ref1.jpg`, `ref2.png`, `ref3.webp`, while meaningful names like `desktop_ui.png` are preserved safely. Deleting `ref2.png` allows the next renamed upload to reuse slot `2` without ever renaming existing files. Run `rdrename OFF` to preserve all uploaded filenames (only adding `_2`, `_3` on duplicate collisions).
- **Resilient `rdinit` bootstrapper**: Self-locates the cloned repository, repairs broken `.venv` symlinks (e.g. switching between Termux and PRoot), and falls back directly to Python if a virtual environment cannot be created.
- **Mobile-first web UI with dedicated Config tab**: Served directly by Python's `http.server` using vanilla HTML, CSS, and JavaScript—features light/dark theme switching, native gallery picker, clipboard paste (`Ctrl+V`), real upload progress, file list management, and a dedicated **Config** section to toggle settings and copy CLI commands right from the browser.
- **Terminal & clipboard integration**: Prints absolute paths immediately on upload and copies them using `termux-clipboard-set`, `pbcopy`, `wl-copy`, `xclip`, `xsel`, or `clip` when available.
- **Security-first design**: Bound exclusively to `127.0.0.1`, authenticated with per-session 256-bit tokens, protected against CSRF/DNS rebinding, hardened against path traversal/symlink escapes, and guarded against malformed images and decompression bombs.

---

## Supported Image Formats

REFdeck validates uploaded files by inspecting binary signatures, container chunks/CRCs, zlib decompression streams, dimensions, and framing in pure Python (plus optional Pillow verification if installed), rather than trusting filenames or declared MIME types:

- **PNG** (`.png`)
- **JPEG / JPG** (`.jpg`)
- **WEBP** (`.webp`)
- **GIF** (`.gif`)
- **BMP** (`.bmp`)

> **Note**: SVG uploads are rejected in v0.1 to avoid active XML/script risks.

---

## Installation

Requires **Python 3.10+**.

### Quick Bootstrap (`rdinit`, recommended)

Clone the repository anywhere, then run `rdinit`:

```bash
git clone <your-repo-url> REFdeck
./REFdeck/rdinit --install-only
```

Or run `./rdinit` inside the cloned `REFdeck` directory once, or run `/path/to/REFdeck/rdinit` directly inside the project directory where you want to upload images.

`rdinit` automatically:

1. Resolves the cloned `REFdeck` repository path from its own script location (even through symlinks).
2. Creates `REFdeck/.venv` and installs REFdeck plus all Python dependencies automatically.
3. Links both `rdinit` and `refdeck` into `~/.local/bin` (or `$PREFIX/bin` on Termux) and configures `PATH` in your shell profile if needed.
4. When run inside a project directory, starts REFdeck targeting that directory (`refdeck --directory "$PWD"`).

After bootstrapping once, navigate to **any** project directory and simply run:

```bash
cd /path/to/your/project
rdinit
# or:
refdeck
```

Useful `rdinit` flags:

- `rdinit --install-only` (`--setup`) — Install dependencies and link commands without launching the server.
- `rdinit --reinstall` (`--update`) — Force re-downloading/reinstalling dependencies.
- `rdinit --direct` — Run directly with Python without creating `.venv`.
- `rdinit --run` — Launch the server even when invoked from inside the `REFdeck` repository itself.
- Any other option (`--port 8765`, `--no-browser`, `--directory`, `--version`) is forwarded directly to `refdeck`.

Toggle smart filename renaming and manage settings/files anytime:

```bash
rdrename ON       # Rename random/generic filenames to refN.ext, keep meaningful names like desktop_ui.png
rdrename OFF      # Preserve all sanitized uploaded filenames without refN renaming
rdrename          # Check current rename mode
rdlist --paths    # Print absolute paths of all uploaded references in refds/
rdclip            # Copy the latest reference path to clipboard (or `rdclip --all`)
rdclean --all     # Clear all REFdeck-managed files inside refds/
rdconfig          # View or update persistent REFdeck settings (`rdconfig set <key> <value>`)
```

### Manual pip Installation (virtual environment)

```bash
git clone <your-repo-url> REFdeck
cd REFdeck
python3 -m venv .venv
source .venv/bin/activate
pip install .
```

For development (with test dependencies):

```bash
pip install -e ".[dev]"
```

---

## Usage

Navigate to any project directory and run:

```bash
refdeck
```

Example terminal output:

```text
REFdeck v0.1.0

Project: /home/user/my-project
Storage: /home/user/my-project/refds/

Server: http://127.0.0.1:8765
Upload URL: http://127.0.0.1:8765/?token=...

Upload page ready!

Press Ctrl+C to stop REFdeck.
```

After uploading images in the browser, REFdeck prints their absolute paths in your terminal:

```text
Uploaded successfully!

/home/user/my-project/refds/ref1.png
/home/user/my-project/refds/ref2.jpg
```

Copy and paste those paths into your AI coding agent. Press `Ctrl+C` to shut down the server cleanly.

---

## CLI Options

| Option | Short | Description |
| --- | --- | --- |
| `--port INTEGER` | `-p` | Local TCP port (`1..65535`) on `127.0.0.1`. Defaults to an available random port. |
| `--no-browser` | | Start without attempting to open a browser automatically. |
| `--directory PATH` | `-d` | Target project directory where `refds/` is created. Defaults to the current working directory. |
| `--version` | `-V` | Show the installed REFdeck version and exit. |
| `--help` | | Display CLI usage information and exit. |

---

## Termux / Android Setup

Install Python and optional Termux API clipboard/browser support:

```bash
pkg update
pkg install python termux-api
termux-setup-storage
```

Create a virtual environment and install REFdeck with pip (zero Rust/C compilation needed):

```bash
git clone <your-repo-url> REFdeck
cd REFdeck
python -m venv .venv
source .venv/bin/activate
pip install -e .
```

Or run `./rdinit --install-only` to automate venv creation and command linking.

*(Optionally, you can also install `pip install ".[pillow]"` or `pkg install python-pillow` if you want Pillow decoding as an extra validation layer alongside the built-in pure-Python validator.)*

### Termux Notes

- **Clipboard integration**: When `termux-clipboard-set` is available on `PATH`, REFdeck automatically copies uploaded file paths to the Android clipboard without failing if Termux:API is unavailable.
- **Storage differences (`$HOME` vs `/sdcard`)**: Android shared storage (`/sdcard` / `~/storage/shared`) uses FUSE/scoped permissions and often disallows POSIX hard links (`EPERM`). REFdeck automatically falls back to exclusive `O_EXCL` file creation when hard-linking is unsupported, and always stores files directly inside your chosen project directory.
- **Compatibility verification note**: REFdeck has been tested on Linux aarch64 inside a Termux PRoot environment (including tests simulating `termux-clipboard-set` invocation and `EPERM` hard-link fallback). Interactive Android browser gallery uploads and live Android `termux-api` daemon clipboard transfers were not tested interactively from an Android UI in this environment.

---

## Remote SSH Usage (Port Forwarding)

When working on a remote Linux host over SSH, keep REFdeck bound strictly to remote `127.0.0.1` and forward the port through your SSH tunnel.

1. Start REFdeck on the remote machine with a known port and `--no-browser`:

   ```bash
   refdeck --port 8765 --no-browser
   ```

2. On your local machine, forward port `8765`:

   ```bash
   ssh -L 8765:127.0.0.1:8765 user@remote-host
   ```

3. Open the `Upload URL` printed by the remote terminal in your **local** browser.

> **Warning**: Never expose REFdeck to `0.0.0.0` or the public internet. Always tunnel through SSH.

---

## Security Model

REFdeck treats every HTTP request and uploaded file as untrusted input:

- **Localhost-only network binding**: Server binds strictly to `127.0.0.1`.
- **Per-session authentication**: Generates a 256-bit random token via `secrets.token_urlsafe(32)` for each session. All `/api/*` endpoints across every HTTP method require the token in `X-REFdeck-Token` or `Authorization: Bearer` headers and verify it in constant time (`hmac.compare_digest`). Access logs are disabled so tokens are never logged.
- **CSRF & DNS rebinding protection**: Validates `Host`, `Origin`, `Sec-Fetch-Site`, and `Referer` headers strictly against `http://127.0.0.1:<port>`. Rejects `Origin: null`, cross-origin requests, and wildcard CORS.
- **Strict response security headers**: Sends `Content-Security-Policy` (`default-src 'none'`, self-only scripts/styles/connections, `frame-ancestors 'none'`), `Referrer-Policy: no-referrer`, `X-Frame-Options: DENY`, `X-Content-Type-Options: nosniff`, and `Cache-Control: no-store`.
- **Streaming upload limits & image verification**:
  - Caps request payload size, maximum files per request (`20`), and per-file size (`15 MB` default) while streaming in `64 KB` chunks to temporary files inside `refds/`.
  - Sniffs binary magic bytes and inspects dimensions before decoding.
  - Validates binary magic bytes, header/frame dimensions (`16384x16384`), pixel caps (`40,000,000`), chunk CRCs, `zlib` decompression streams, and end-of-image framing in pure Python (plus optional Pillow verification when installed) to catch malformed uploads and decompression bombs.
  - Never uses client filenames or MIME headers for storage paths.
- **Filesystem containment**: Rejects symlinked `refds/` or `.gitignore`, uses `O_DIRECTORY | O_NOFOLLOW` descriptor checks where supported, validates deletions strictly against `MANAGED_FILENAME_RE` (`^[A-Za-z0-9][A-Za-z0-9_-]{0,99}\.(png|jpg|webp|gif|bmp)$`), and cleans up temporary files on failure or shutdown.

---

## Troubleshooting

- **Port already in use**: Omit `--port` so REFdeck chooses an open local port automatically, or pick a different port with `refdeck --port 8766`.
- **`.gitignore` is read-only**: REFdeck prints a warning and continues running. Add `refds/` to `.gitignore` manually.
- **Browser did not open**: Copy and open the printed `Upload URL` manually in your browser. Over SSH, browser auto-opening is skipped intentionally.
- **Clipboard did not update**: Install `termux-api` (Termux), `wl-clipboard` or `xclip`/`xsel` (Linux), or rely on the absolute paths printed directly in your terminal.
- **Project directory not writable**: Check directory permissions or run with `--directory /path/to/writable/project`.

---

## Development

### Project Layout

```text
REFdeck/
├── rdinit
├── refdeck/
│   ├── __init__.py
│   ├── cli.py
│   ├── rename_cli.py
│   ├── extra_cli.py
│   ├── naming.py
│   ├── multipart.py
│   ├── server.py
│   ├── uploader.py
│   ├── storage.py
│   ├── security.py
│   ├── clipboard.py
│   ├── config.py
│   └── web/
│       ├── index.html
│       ├── style.css
│       └── app.js
├── tests/
│   ├── conftest.py
│   ├── test_storage.py
│   ├── test_upload.py
│   ├── test_security.py
│   ├── test_gitignore.py
│   ├── test_naming.py
│   ├── test_extra_cli.py
│   ├── test_rdinit.py
│   └── test_cli.py
├── pyproject.toml
├── README.md
├── LICENSE
└── .gitignore
```

*(Note: Static web assets reside under `refdeck/web/` so standard wheel installations package them cleanly alongside the Python module.)*

### Running Tests

```bash
python3 -m pytest -v
```

---

## Contributing

1. Keep dependencies minimal and compatible with Python 3.10+ and Termux.
2. Preserve strict localhost binding, token verification, origin validation, and filesystem containment guarantees.
3. Add or update automated tests in `tests/` for any bug fix or behavior change, and run `python3 -m pytest -v` before opening a pull request.
