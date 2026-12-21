"""Centralized CLI command configuration, validation, and cross-platform shim installer."""

from __future__ import annotations

from dataclasses import dataclass, field
import json
import os
from pathlib import Path
import re
import shlex
import sys
from typing import Any

from .config import WINDOWS_RESERVED_STEMS, ConfigError, get_user_config_dir

ACTION_ORDER: tuple[str, ...] = ("serve", "rename", "list", "clean", "config", "clip")

DEFAULT_COMMANDS: dict[str, str] = {
    "serve": "refdeck",
    "rename": "rdrename",
    "list": "rdlist",
    "clean": "rdclean",
    "config": "rdconfig",
    "clip": "rdclip",
}

ACTION_DESCRIPTIONS: dict[str, str] = {
    "serve": "Launch local upload server",
    "rename": "Toggle smart naming ON/OFF",
    "list": "List uploaded references",
    "clean": "Remove managed files in refds/",
    "config": "Manage settings and CLI commands",
    "clip": "Copy newest reference path",
}

VALID_COMMAND_NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")

RESERVED_INTERNAL_COMMANDS: frozenset[str] = frozenset({"rdinit"})
_DISALLOWED_SUFFIXES: tuple[str, ...] = (".exe", ".bat", ".cmd", ".ps1", ".sh", ".py")
_TOML_SECTION_RE = re.compile(r"^\[([A-Za-z0-9_.-]+)\]$")


class CommandConfigError(ConfigError):
    """Raised when commands.toml cannot be parsed or fails validation."""


@dataclass(frozen=True)
class CommandConfig:
    """Validated user-facing command names and aliases decoupled from Python functions."""

    commands: dict[str, str] = field(default_factory=lambda: dict(DEFAULT_COMMANDS))
    aliases: dict[str, list[str]] = field(
        default_factory=lambda: {k: [] for k in ACTION_ORDER}
    )
    source_path: Path | None = None

    def get_command(self, action: str) -> str:
        """Return the primary configured command name for an action."""
        if action not in DEFAULT_COMMANDS:
            raise CommandConfigError(f"Unknown command action: {action}")
        return self.commands.get(action, DEFAULT_COMMANDS[action])

    def all_names_by_action(self) -> dict[str, list[str]]:
        """Return ordered unique CLI names (primary + aliases) per action."""
        result: dict[str, list[str]] = {}
        for action in ACTION_ORDER:
            names = [self.get_command(action)]
            for alias in self.aliases.get(action, []):
                if alias not in names:
                    names.append(alias)
            result[action] = names
        return result

    def resolve_action(self, invocation_name: str) -> str | None:
        """Map an invoked command name or alias back to an internal action key."""
        stem = Path(invocation_name).stem.lower()
        for action in ACTION_ORDER:
            if self.get_command(action).lower() == stem:
                return action
            for alias in self.aliases.get(action, []):
                if alias.lower() == stem:
                    return action
        return None

    def to_dict(self) -> dict[str, Any]:
        """Serialize command configuration for API and CLI output."""
        return {
            "commands": dict(self.commands),
            "aliases": {k: list(self.aliases.get(k, [])) for k in ACTION_ORDER},
            "source_path": str(self.source_path) if self.source_path else None,
        }


def configured_command_name(action: str) -> str:
    """Return the configured command name for `action`, or its default if the config is invalid.

    Used for help text and hints, which must still render when commands.toml is broken.
    """
    try:
        return load_commands_config().get_command(action)
    except CommandConfigError:
        return DEFAULT_COMMANDS[action]


def get_repo_commands_path() -> Path | None:
    """Locate commands.toml in the source checkout if present.

    Only honoured inside a REFdeck checkout (next to pyproject.toml). When
    installed from a wheel the parent directory is site-packages, where an
    unrelated commands.toml must never be picked up.
    """
    repo_root = Path(__file__).resolve().parent.parent
    candidate = repo_root / "commands.toml"
    if candidate.is_file() and (repo_root / "pyproject.toml").is_file():
        return candidate
    return None


def get_user_commands_path() -> Path:
    """Return user-scoped commands.toml override path."""
    return get_user_config_dir() / "commands.toml"


def _strip_toml_comment(line: str) -> str:
    """Strip '#' comments outside single/double quotes."""
    in_single = False
    in_double = False
    escaped = False
    for idx, ch in enumerate(line):
        if escaped:
            escaped = False
            continue
        if ch == "\\" and in_double:
            escaped = True
            continue
        if ch == "'" and not in_double:
            in_single = not in_single
        elif ch == '"' and not in_single:
            in_double = not in_double
        elif ch == "#" and not in_single and not in_double:
            return line[:idx]
    return line


def _parse_toml_string(raw: str) -> str:
    value = raw.strip()
    if len(value) >= 2 and value[0] == '"' and value[-1] == '"':
        inner = value[1:-1]
        if "\\" in inner:
            inner = inner.replace('\\"', '"').replace("\\\\", "\\")
        return inner
    if len(value) >= 2 and value[0] == "'" and value[-1] == "'":
        return value[1:-1]
    raise CommandConfigError(f"Expected quoted TOML string, got: {raw}")


def _parse_toml_array(raw: str) -> list[str]:
    text = raw.strip()
    if not (text.startswith("[") and text.endswith("]")):
        raise CommandConfigError(f"Expected TOML array, got: {raw}")
    inner = text[1:-1].strip()
    if not inner:
        return []
    items: list[str] = []
    cur: list[str] = []
    quote_char: str | None = None
    escaped = False
    for ch in inner:
        if escaped:
            cur.append(ch)
            escaped = False
            continue
        if ch == "\\" and quote_char == '"':
            cur.append(ch)
            escaped = True
            continue
        if quote_char:
            cur.append(ch)
            if ch == quote_char:
                quote_char = None
            continue
        if ch in ('"', "'"):
            quote_char = ch
            cur.append(ch)
        elif ch == ",":
            token = "".join(cur).strip()
            if token:
                items.append(_parse_toml_string(token))
            cur = []
        else:
            cur.append(ch)
    if quote_char is not None:
        raise CommandConfigError("Unterminated string inside TOML array.")
    tail = "".join(cur).strip()
    if tail:
        items.append(_parse_toml_string(tail))
    return items


def _fallback_parse_toml(content: str) -> dict[str, Any]:
    """Minimal pure-Python TOML parser for Python 3.10 fallback (no third-party tomli)."""
    data: dict[str, Any] = {}
    current_section: str | None = None
    lines = content.splitlines()
    idx = 0
    while idx < len(lines):
        line = _strip_toml_comment(lines[idx]).strip()
        idx += 1
        if not line:
            continue
        sec_match = _TOML_SECTION_RE.match(line)
        if sec_match:
            current_section = sec_match.group(1)
            if "." in current_section:
                raise CommandConfigError(
                    f"Unsupported nested TOML section: [{current_section}]"
                )
            data.setdefault(current_section, {})
            continue
        if "=" not in line:
            raise CommandConfigError(f"Invalid TOML syntax: {line}")
        key, raw_val = line.split("=", 1)
        key = key.strip()
        raw_val = raw_val.strip()
        if not re.match(r"^[A-Za-z0-9_-]+$", key):
            raise CommandConfigError(f"Invalid TOML key: {key}")
        while raw_val.startswith("[") and not raw_val.endswith("]"):
            if idx >= len(lines):
                raise CommandConfigError(f"Unterminated array for key '{key}'.")
            next_part = _strip_toml_comment(lines[idx]).strip()
            idx += 1
            raw_val = f"{raw_val} {next_part}".strip()
        if raw_val.startswith("["):
            parsed_val: Any = _parse_toml_array(raw_val)
        else:
            parsed_val = _parse_toml_string(raw_val)
        target = data if current_section is None else data[current_section]
        target[key] = parsed_val
    return data


def parse_toml_text(content: str) -> dict[str, Any]:
    """Parse TOML configuration using stdlib tomllib when available (3.11+) or fallback."""
    try:
        import tomllib  # type: ignore[import-not-found]

        return tomllib.loads(content)
    except ModuleNotFoundError:
        return _fallback_parse_toml(content)
    except Exception as exc:
        raise CommandConfigError(f"Invalid TOML syntax: {exc}") from exc


def validate_command_name(name: Any, *, field_label: str) -> str:
    """Validate a single user-configured command or alias name."""
    if not isinstance(name, str):
        raise CommandConfigError(f"{field_label} must be a string.")
    cleaned = name.strip()
    if cleaned != name or not cleaned:
        raise CommandConfigError(
            f"{field_label} must be non-empty without surrounding whitespace."
        )
    if not VALID_COMMAND_NAME_RE.match(cleaned):
        raise CommandConfigError(
            f"{field_label} '{cleaned}' may only contain ASCII letters, digits, '.', '_', or '-' "
            "and must start with a letter or digit."
        )
    lowered = cleaned.lower()
    if lowered in WINDOWS_RESERVED_STEMS:
        raise CommandConfigError(f"{field_label} '{cleaned}' uses a reserved system name.")
    if lowered in RESERVED_INTERNAL_COMMANDS:
        raise CommandConfigError(
            f"{field_label} '{cleaned}' conflicts with built-in bootstrapper '{cleaned}'."
        )
    if any(lowered.endswith(ext) for ext in _DISALLOWED_SUFFIXES):
        raise CommandConfigError(
            f"{field_label} '{cleaned}' should not include a shell/executable file suffix."
        )
    return cleaned


def validate_commands_mapping(
    raw_data: dict[str, Any],
    *,
    source_path: Path | None = None,
) -> CommandConfig:
    """Validate parsed TOML data against supported actions and detect collisions."""
    if not isinstance(raw_data, dict):
        raise CommandConfigError("commands.toml root must be a TOML table.")

    allowed_sections = {"commands", "aliases"}
    unknown_sections = set(raw_data.keys()) - allowed_sections
    if unknown_sections:
        joined = ", ".join(sorted(unknown_sections))
        raise CommandConfigError(
            f"Unknown section(s) in commands.toml: {joined}. Allowed sections: commands, aliases."
        )

    commands: dict[str, str] = dict(DEFAULT_COMMANDS)
    raw_commands = raw_data.get("commands", {})
    if not isinstance(raw_commands, dict):
        raise CommandConfigError("[commands] must be a TOML table.")

    unknown_actions = set(raw_commands.keys()) - set(ACTION_ORDER)
    if unknown_actions:
        joined = ", ".join(sorted(unknown_actions))
        allowed = ", ".join(ACTION_ORDER)
        raise CommandConfigError(
            f"Unknown key(s) in [commands]: {joined}. Valid actions: {allowed}."
        )

    for action in ACTION_ORDER:
        if action in raw_commands:
            commands[action] = validate_command_name(
                raw_commands[action], field_label=f"commands.{action}"
            )

    aliases: dict[str, list[str]] = {k: [] for k in ACTION_ORDER}
    raw_aliases = raw_data.get("aliases", {})
    if not isinstance(raw_aliases, dict):
        raise CommandConfigError("[aliases] must be a TOML table.")

    unknown_alias_keys = set(raw_aliases.keys()) - set(ACTION_ORDER)
    if unknown_alias_keys:
        joined = ", ".join(sorted(unknown_alias_keys))
        allowed = ", ".join(ACTION_ORDER)
        raise CommandConfigError(
            f"Unknown key(s) in [aliases]: {joined}. Valid actions: {allowed}."
        )

    for action in ACTION_ORDER:
        if action in raw_aliases:
            val = raw_aliases[action]
            if not isinstance(val, list):
                raise CommandConfigError(f"aliases.{action} must be a list of strings.")
            aliases[action] = [
                validate_command_name(item, field_label=f"aliases.{action}")
                for item in val
            ]

    seen: dict[str, str] = {}
    for action in ACTION_ORDER:
        cmd_name = commands[action]
        key = cmd_name.lower()
        if key in seen:
            raise CommandConfigError(
                f"Command name collision: '{cmd_name}' is used by both '{seen[key]}' and 'commands.{action}'."
            )
        seen[key] = f"commands.{action}"

    for action in ACTION_ORDER:
        for alias_name in aliases[action]:
            key = alias_name.lower()
            if key in seen:
                raise CommandConfigError(
                    f"Command alias collision: '{alias_name}' in aliases.{action} conflicts with '{seen[key]}'."
                )
            seen[key] = f"aliases.{action}"

    return CommandConfig(commands=commands, aliases=aliases, source_path=source_path)


def _merge_command_dicts(base: dict[str, Any], overlay: dict[str, Any]) -> dict[str, Any]:
    merged: dict[str, Any] = {
        "commands": dict(base.get("commands", {})),
        "aliases": dict(base.get("aliases", {})),
    }
    for sec in ("commands", "aliases"):
        if sec in overlay:
            if not isinstance(overlay[sec], dict):
                raise CommandConfigError(f"[{sec}] must be a TOML table.")
            merged[sec].update(overlay[sec])
    unknown = set(overlay.keys()) - {"commands", "aliases"}
    for key in unknown:
        merged[key] = overlay[key]
    return merged


def load_commands_config(explicit_path: Path | None = None) -> CommandConfig:
    """Load and validate REFdeck CLI command configuration from commands.toml files.

    Precedence:
      1. `explicit_path` (if provided)
      2. `REFDECK_COMMANDS_FILE` environment variable (if set)
      3. Repository `commands.toml` overlaid with user `~/.config/refdeck/commands.toml`
    """
    env_override = os.environ.get("REFDECK_COMMANDS_FILE", "").strip()
    if explicit_path is not None:
        if not explicit_path.is_file():
            raise CommandConfigError(f"Command config file not found: {explicit_path}")
        try:
            content = explicit_path.read_text(encoding="utf-8")
        except OSError as exc:
            raise CommandConfigError(f"Cannot read {explicit_path}: {exc}") from exc
        parsed = parse_toml_text(content)
        return validate_commands_mapping(parsed, source_path=explicit_path)

    if env_override:
        env_path = Path(env_override).expanduser()
        if not env_path.is_file():
            raise CommandConfigError(
                f"REFDECK_COMMANDS_FILE points to missing file: {env_path}"
            )
        try:
            content = env_path.read_text(encoding="utf-8")
        except OSError as exc:
            raise CommandConfigError(f"Cannot read {env_path}: {exc}") from exc
        parsed = parse_toml_text(content)
        return validate_commands_mapping(parsed, source_path=env_path)

    merged: dict[str, Any] = {"commands": dict(DEFAULT_COMMANDS), "aliases": {}}
    source_path: Path | None = None

    repo_toml = get_repo_commands_path()
    if repo_toml is not None and repo_toml.is_file():
        try:
            content = repo_toml.read_text(encoding="utf-8")
        except OSError as exc:
            raise CommandConfigError(f"Cannot read {repo_toml}: {exc}") from exc
        parsed = parse_toml_text(content)
        # Validate repo file early so unknown keys or syntax issues fail loudly.
        validate_commands_mapping(parsed, source_path=repo_toml)
        merged = _merge_command_dicts(merged, parsed)
        source_path = repo_toml

    user_toml = get_user_commands_path()
    if user_toml.is_file():
        try:
            content = user_toml.read_text(encoding="utf-8")
        except OSError as exc:
            raise CommandConfigError(f"Cannot read {user_toml}: {exc}") from exc
        parsed = parse_toml_text(content)
        validate_commands_mapping(parsed, source_path=user_toml)
        merged = _merge_command_dicts(merged, parsed)
        source_path = user_toml

    return validate_commands_mapping(merged, source_path=source_path)


def format_commands_toml(config: CommandConfig) -> str:
    """Serialize a CommandConfig back into clean commands.toml format."""
    lines = ["[commands]"]
    for action in ACTION_ORDER:
        lines.append(f'{action} = "{config.get_command(action)}"')
    lines.append("")
    lines.append("[aliases]")
    for action in ACTION_ORDER:
        alias_list = config.aliases.get(action, [])
        encoded = ", ".join(f'"{a}"' for a in alias_list)
        lines.append(f"{action} = [{encoded}]")
    lines.append("")
    return "\n".join(lines)


def get_default_bin_dir() -> Path:
    """Choose the standard user-writable executable directory on the current OS."""
    override = os.environ.get("RDINIT_BIN_DIR", "").strip()
    if override:
        return Path(override).expanduser()

    if os.name == "nt":
        # Prefer the active Python environment's Scripts directory so installed
        # console wrappers stay immediately runnable when Python is on PATH.
        py_scripts = Path(sys.executable).resolve().parent / "Scripts"
        if py_scripts.is_dir():
            return py_scripts
        local_app_data = os.environ.get("LOCALAPPDATA", "").strip()
        if local_app_data:
            return Path(local_app_data) / "REFdeck" / "bin"
        return Path.home() / ".local" / "bin"

    prefix = os.environ.get("PREFIX", "").strip()
    if prefix:
        prefix_bin = Path(prefix) / "bin"
        path_entries = os.environ.get("PATH", "").split(os.pathsep)
        if str(prefix_bin) in path_entries and prefix_bin.is_dir() and os.access(prefix_bin, os.W_OK):
            return prefix_bin

    xdg_bin = os.environ.get("XDG_BIN_HOME", "").strip()
    if xdg_bin:
        return Path(xdg_bin).expanduser()
    return Path.home() / ".local" / "bin"


def _dispatch_args_for_action(action: str) -> tuple[str, list[str]]:
    if action == "serve":
        return ("refdeck.cli", [])
    if action == "rename":
        return ("refdeck.rename_cli", [])
    if action in ("list", "clean", "config", "clip"):
        return ("refdeck.extra_cli", [f"--rdcmd={action}"])
    raise CommandConfigError(f"Unsupported command action: {action}")


_SHIM_OWNERSHIP_MARKER = b"refdeck"


def _is_replaceable_shim(path: Path, previous_files: list[str]) -> bool:
    """Return True if `path` may be (over)written by the shim installer.

    Never clobber unrelated programs (e.g. a misconfigured alias named `git` in
    `$PREFIX/bin`). Existing files are replaced only when REFdeck wrote them
    (manifest) or they are recognisably REFdeck launchers (wrapper scripts,
    pip console scripts, or links to them).
    """
    if not path.exists() and not path.is_symlink():
        return True
    if path.name in previous_files:
        return True
    if path.is_symlink():
        try:
            if _SHIM_OWNERSHIP_MARKER.decode() in os.readlink(path).lower():
                return True
        except OSError:
            pass
    try:
        with open(path, "rb") as fh:
            head = fh.read(4096)
    except OSError:
        return False
    return _SHIM_OWNERSHIP_MARKER in head.lower()


def install_command_shims(
    target_dir: Path | None = None,
    config: CommandConfig | None = None,
    *,
    python_exe: str | None = None,
    repo_dir: Path | None = None,
) -> tuple[Path, list[Path]]:
    """Generate cross-platform wrapper executables for all configured commands and aliases."""
    cfg = config or load_commands_config()
    bin_dir = (target_dir or get_default_bin_dir()).expanduser().resolve()
    bin_dir.mkdir(parents=True, exist_ok=True)
    py = python_exe or sys.executable
    manifest_path = bin_dir / ".refdeck-commands.json"

    previous_files: list[str] = []
    if manifest_path.is_file():
        try:
            loaded = json.loads(manifest_path.read_text(encoding="utf-8"))
            if isinstance(loaded, list):
                previous_files = [str(item) for item in loaded if isinstance(item, str)]
        except (OSError, ValueError):
            previous_files = []

    written: list[Path] = []
    written_names: list[str] = []

    # Refuse up front (before writing anything) if a target belongs to another program.
    conflicts: list[str] = []
    for names in cfg.all_names_by_action().values():
        for cmd_name in names:
            target = bin_dir / (f"{cmd_name}.cmd" if os.name == "nt" else cmd_name)
            if not _is_replaceable_shim(target, previous_files):
                conflicts.append(str(target))
    if conflicts:
        raise CommandConfigError(
            "Refusing to overwrite existing non-REFdeck file(s): "
            + ", ".join(conflicts)
            + ". Rename the command/alias in commands.toml or choose another --bin-dir."
        )

    for action, names in cfg.all_names_by_action().items():
        module_name, extra_args = _dispatch_args_for_action(action)
        for cmd_name in names:
            if os.name == "nt":
                wrapper_path = bin_dir / f"{cmd_name}.cmd"
                arg_str = " ".join(extra_args)
                extra_chunk = f" {arg_str}" if arg_str else ""
                if repo_dir is not None:
                    content = (
                        "@echo off\r\n"
                        f'set "PYTHONPATH={repo_dir};%PYTHONPATH%"\r\n'
                        f'"{py}" -m {module_name}{extra_chunk} %*\r\n'
                    )
                else:
                    content = (
                        "@echo off\r\n"
                        f'"{py}" -m {module_name}{extra_chunk} %*\r\n'
                    )
                wrapper_path.write_text(content, encoding="utf-8")
            else:
                wrapper_path = bin_dir / cmd_name
                if wrapper_path.is_symlink():
                    wrapper_path.unlink()
                quoted_py = shlex.quote(py)
                quoted_args = " ".join(shlex.quote(a) for a in extra_args)
                extra_chunk = f" {quoted_args}" if quoted_args else ""
                if repo_dir is not None:
                    quoted_repo = shlex.quote(str(repo_dir))
                    pythonpath_line = f'export PYTHONPATH={quoted_repo}"${{PYTHONPATH:+:$PYTHONPATH}}"\n'
                else:
                    pythonpath_line = ""
                content = (
                    "#!/usr/bin/env sh\n"
                    f"{pythonpath_line}"
                    f'exec {quoted_py} -m {module_name}{extra_chunk} "$@"\n'
                )
                wrapper_path.write_text(content, encoding="utf-8")
                os.chmod(wrapper_path, 0o755)
            written.append(wrapper_path)
            written_names.append(wrapper_path.name)

    for old_name in previous_files:
        if old_name not in written_names:
            stale = bin_dir / old_name
            try:
                if stale.is_file() or stale.is_symlink():
                    stale.unlink()
            except OSError:
                pass

    try:
        manifest_path.write_text(json.dumps(written_names, indent=2), encoding="utf-8")
    except OSError:
        pass

    return bin_dir, written


def render_shell_aliases(shell: str, config: CommandConfig | None = None) -> str:
    """Render shell alias/function definitions for Bash, Zsh, Termux, PowerShell, or CMD."""
    cfg = config or load_commands_config()
    normalized = shell.strip().lower()
    if normalized in ("bash", "zsh", "sh", "termux"):
        lines = [f"# REFdeck aliases for {normalized} (paste into your shell rc file)"]
        for action, names in cfg.all_names_by_action().items():
            module_name, extra_args = _dispatch_args_for_action(action)
            extra = " " + " ".join(extra_args) if extra_args else ""
            py_cmd = shlex.quote(sys.executable)
            for name in names:
                lines.append(f"alias {name}='{py_cmd} -m {module_name}{extra}'")
        return "\n".join(lines)
    if normalized in ("powershell", "pwsh"):
        lines = ["# REFdeck functions for PowerShell ($PROFILE)"]
        for action, names in cfg.all_names_by_action().items():
            module_name, extra_args = _dispatch_args_for_action(action)
            extra = " " + " ".join(extra_args) if extra_args else ""
            for name in names:
                lines.append(
                    f"function {name} {{ & '{sys.executable}' -m {module_name}{extra} @args }}"
                )
        return "\n".join(lines)
    if normalized in ("cmd", "doskey", "windows"):
        lines = ["REM REFdeck doskey macros for Windows Command Prompt"]
        for action, names in cfg.all_names_by_action().items():
            module_name, extra_args = _dispatch_args_for_action(action)
            extra = " " + " ".join(extra_args) if extra_args else ""
            for name in names:
                lines.append(
                    f'doskey {name}="{sys.executable}" -m {module_name}{extra} $*'
                )
        return "\n".join(lines)
    raise CommandConfigError(
        f"Unsupported shell '{shell}'. Choose from: bash, zsh, termux, powershell, cmd."
    )


def dispatch_action(action: str, argv: list[str] | None = None) -> int:
    """Invoke the underlying Python entry point for a logical REFdeck action."""
    if action == "serve":
        from .cli import main as serve_main

        return int(serve_main(argv))
    if action == "rename":
        from .rename_cli import main as rename_main

        return int(rename_main(argv))
    if action in ("list", "clean", "config", "clip"):
        from .extra_cli import dispatch_named_command

        return int(dispatch_named_command(action, argv))
    raise CommandConfigError(f"Unknown command action: {action}")


def main(argv: list[str] | None = None) -> int:
    """Internal dispatcher entrypoint for generated shims (`python -m refdeck.commands_config`)."""
    args = list(sys.argv[1:] if argv is None else argv)
    if args and args[0] == "dispatch" and len(args) >= 2:
        action = args[1]
        return dispatch_action(action, args[2:])
    if args and args[0] == "install":
        target: Path | None = None
        repo_dir: Path | None = None
        idx = 1
        while idx < len(args):
            item = args[idx]
            if item.startswith("--repo-dir="):
                repo_dir = Path(item.split("=", 1)[1])
            elif item == "--list-names":
                try:
                    cfg = load_commands_config()
                except CommandConfigError as exc:
                    print(f"error: {exc}", file=sys.stderr)
                    return 1
                names = [n for group in cfg.all_names_by_action().values() for n in group]
                print(", ".join(names))
                return 0
            elif target is None:
                target = Path(item)
            idx += 1
        try:
            cfg = load_commands_config()
            bin_dir, written = install_command_shims(target, cfg, repo_dir=repo_dir)
        except (CommandConfigError, OSError) as exc:
            print(f"error: {exc}", file=sys.stderr)
            return 1
        names = ", ".join(p.name for p in written)
        print(f"ok: installed {len(written)} REFdeck command(s) in {bin_dir}: {names}")
        return 0
    if args and args[0] == "list-names":
        try:
            cfg = load_commands_config()
        except CommandConfigError as exc:
            print(f"error: {exc}", file=sys.stderr)
            return 1
        names = [n for group in cfg.all_names_by_action().values() for n in group]
        print(", ".join(names))
        return 0
    try:
        cfg = load_commands_config()
    except CommandConfigError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    print(format_commands_toml(cfg), end="")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
