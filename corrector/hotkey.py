#!/usr/bin/env python3
import argparse
import difflib
import errno
import fcntl
import html
import http.client
import json
import os
import shutil
import stat
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import TextIO

from corrector.config import (
    DEFAULT_HOST,
    DEFAULT_KEEP_ALIVE,
    DEFAULT_MODEL,
    DEFAULT_PASTE_KEY_EVDEV,
    DEFAULT_TIMEOUT,
    Config,
    config_dir,
    load_config,
    parse_keep_alive,
    resolve_per_line,
    validate_host,
    validate_model,
    validate_paste_key_evdev,
    validate_timeout,
)
from corrector.pipeline import RunStats, correct_text

TEXT_MIME_ORDER = ("text/plain;charset=utf-8", "text/plain")
MAX_PREVIEW_CHARS = 1500
CLIP_TIMEOUT = 3

TERMINAL_CLASSES = frozenset(
    {
        "konsole",
        "org.kde.konsole",
        "kitty",
        "alacritty",
        "org.wezfurlong.wezterm",
        "wezterm",
        "foot",
        "footclient",
        "com.mitchellh.ghostty",
        "ghostty",
        "gnome-terminal",
        "gnome-terminal-server",
        "xfce4-terminal",
        "tilix",
        "xterm",
        "terminator",
        "rio",
        "warp",
    }
)

# Linux evdev keycodes (LIFO release order); physical V = 47 (US QWERTY/Colemak).
def build_paste_args(
    is_terminal: bool,
    paste_key_evdev: int = DEFAULT_PASTE_KEY_EVDEV,
) -> list[str]:
    key = validate_paste_key_evdev(paste_key_evdev)
    if is_terminal:
        return [
            "ydotool", "key", "--key-delay", "25",
            "29:1", "42:1", f"{key}:1", f"{key}:0", "42:0", "29:0",
        ]
    return ["ydotool", "key", "--key-delay", "25", "29:1", f"{key}:1", f"{key}:0", "29:0"]


PASTE_GUI_ARGS = build_paste_args(False)
PASTE_TERM_ARGS = build_paste_args(True)

RunFn = Callable[..., subprocess.CompletedProcess]


@dataclass
class ClipboardBackup:
    data: bytes
    mime: str
    sensitive: bool


def pick_text_mime(list_types_output: str) -> str | None:
    types = {line.strip() for line in list_types_output.splitlines() if line.strip()}
    for mime in TEXT_MIME_ORDER:
        if mime in types:
            return mime
    return None


def _clip_preview(text: str, limit: int = MAX_PREVIEW_CHARS) -> str:
    if len(text) <= limit:
        return text
    return text[:limit] + "\n...[truncated]"


def format_preview(original: str, corrected: str) -> str:
    if "\n" in original or "\n" in corrected:
        diff = "".join(
            difflib.unified_diff(
                original.splitlines(keepends=True),
                corrected.splitlines(keepends=True),
                fromfile="original",
                tofile="corrected",
                n=1,
            )
        )
        body = f"Replace clipboard with corrected text?\n\n{_clip_preview(diff)}"
    else:
        body = (
            "Replace clipboard with corrected text?\n\n"
            f"- {_clip_preview(original)}\n"
            f"+ {_clip_preview(corrected)}"
        )
    # kdialog --yesno parses Qt AutoText HTML, so escape clipboard characters explicitly.
    return f"<html><body><pre>{html.escape(body)}</pre></body></html>"


def _notify(
    run_fn: RunFn,
    message: str,
    *,
    expire_ms: int = 2500,
    replace_id: str | None = None,
) -> str | None:
    cmd = [
        "notify-send",
        "--app-name=keyboard-autocorrect",
        "--print-id",
        f"--expire-time={expire_ms}",
    ]
    if replace_id:
        cmd.append(f"--replace-id={replace_id}")
    cmd.extend(["Autocorrect", message])
    try:
        res = run_fn(
            cmd,
            capture_output=True,
            text=True,
            check=False,
            timeout=5,
            close_fds=True,
        )
        out = (res.stdout or "").strip()
        return out if out.isdigit() else replace_id
    except (OSError, subprocess.TimeoutExpired):
        return replace_id


def _read_selection(
    run_fn: RunFn, *, primary: bool = False
) -> tuple[str | None, str | None]:
    base = ["wl-paste", "--primary"] if primary else ["wl-paste"]
    try:
        types_res = run_fn(
            [*base, "--list-types"],
            capture_output=True,
            text=True,
            check=False,
            timeout=CLIP_TIMEOUT,
            close_fds=True,
        )
        if types_res.returncode != 0:
            return None, None
        mime = pick_text_mime(types_res.stdout)
        if mime is None:
            return None, None
        paste_res = run_fn(
            [*base, "--no-newline", "--type", mime],
            capture_output=True,
            text=True,
            check=False,
            timeout=CLIP_TIMEOUT,
            close_fds=True,
        )
    except subprocess.TimeoutExpired:
        return None, None
    if paste_res.returncode != 0 or not paste_res.stdout.strip():
        return None, None
    return paste_res.stdout, mime


def _write_sensitive_clipboard(
    text: str, run_fn: RunFn, mime: str = "text/plain;charset=utf-8"
) -> bool:
    # DEVNULL + close_fds ensures the wl-copy daemon never inherits the flock FD.
    try:
        res = run_fn(
            ["wl-copy", "--sensitive", "--type", mime],
            input=text,
            text=True,
            check=False,
            timeout=CLIP_TIMEOUT,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            close_fds=True,
        )
    except (OSError, subprocess.TimeoutExpired):
        return False
    return res.returncode == 0


def _backup_clipboard(run_fn: RunFn) -> tuple[ClipboardBackup | None, bool]:
    """Return (backup, has_non_text). Never drops images or rich HTML silently."""
    try:
        types_res = run_fn(
            ["wl-paste", "--list-types"],
            capture_output=True,
            text=True,
            check=False,
            timeout=CLIP_TIMEOUT,
            close_fds=True,
        )
    except (OSError, subprocess.TimeoutExpired):
        return None, False
    if types_res.returncode != 0:
        return None, False
    types = [line.strip() for line in types_res.stdout.splitlines() if line.strip()]
    if not types:
        return None, False
    sensitive = any("passwordmanagerhint" in t.lower() for t in types)
    has_image = any(t.startswith("image/") for t in types)
    if has_image:
        return None, True
    mime = pick_text_mime(types_res.stdout)
    if mime is None:
        return None, True
    try:
        paste_res = run_fn(
            ["wl-paste", "--no-newline", "--type", mime],
            capture_output=True,
            check=False,
            timeout=CLIP_TIMEOUT,
            close_fds=True,
        )
    except (OSError, subprocess.TimeoutExpired):
        return None, False
    if paste_res.returncode != 0 or not paste_res.stdout:
        return None, False
    return ClipboardBackup(data=paste_res.stdout, mime=mime, sensitive=sensitive), False


def _restore_clipboard(backup: ClipboardBackup, run_fn: RunFn) -> None:
    cmd = ["wl-copy"]
    if backup.sensitive:
        cmd.append("--sensitive")
    cmd.extend(["--type", backup.mime])
    try:
        run_fn(
            cmd,
            input=backup.data,
            check=False,
            timeout=CLIP_TIMEOUT,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            close_fds=True,
        )
    except (OSError, subprocess.TimeoutExpired):
        pass


def is_terminal_class(resource_class: str) -> bool:
    return resource_class.strip().lower() in TERMINAL_CLASSES


def get_active_window_class(run_fn: RunFn = subprocess.run) -> str:
    marker = f"KA_CLS_{os.getpid()}:"
    js = f'var a=workspace.activeWindow; print("{marker}"+(a?a.resourceClass:""));\n'
    script_name = f"keyboard_autocorrect_probe_{os.getpid()}"
    tmp_path: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w", suffix=".js", prefix="ka_kwin_", delete=False, encoding="utf-8"
        ) as tf:
            tf.write(js)
            tmp_path = Path(tf.name)
        since = str(int(time.time()) - 1)
        load = run_fn(
            [
                "qdbus6",
                "org.kde.KWin",
                "/Scripting",
                "org.kde.kwin.Scripting.loadScript",
                str(tmp_path),
                script_name,
            ],
            capture_output=True,
            text=True,
            check=False,
            timeout=3,
            close_fds=True,
        )
        script_id = load.stdout.strip()
        if load.returncode != 0 or not script_id or script_id == "-1":
            return ""
        # Run only the loaded probe object; never call Scripting.start().
        run_fn(
            [
                "qdbus6",
                "org.kde.KWin",
                f"/Scripting/Script{script_id}",
                "org.kde.kwin.Script.run",
            ],
            capture_output=True,
            text=True,
            check=False,
            timeout=3,
            close_fds=True,
        )
        for _ in range(4):
            time.sleep(0.05)
            log = run_fn(
                [
                    "journalctl",
                    "_COMM=kwin_wayland",
                    "-o",
                    "cat",
                    f"--since=@{since}",
                    "-n",
                    "40",
                ],
                capture_output=True,
                text=True,
                check=False,
                timeout=3,
                close_fds=True,
            )
            if log.returncode == 0:
                for line in reversed(log.stdout.splitlines()):
                    if marker in line:
                        return line.split(marker, 1)[1].strip()
    except (OSError, subprocess.TimeoutExpired):
        return ""
    finally:
        try:
            run_fn(
                [
                    "qdbus6",
                    "org.kde.KWin",
                    "/Scripting",
                    "org.kde.kwin.Scripting.unloadScript",
                    script_name,
                ],
                check=False,
                timeout=3,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                close_fds=True,
            )
        except (OSError, subprocess.TimeoutExpired):
            pass
        if tmp_path is not None:
            try:
                tmp_path.unlink(missing_ok=True)
            except OSError:
                pass
    return ""


def _send_paste_chord(
    *,
    is_terminal: bool,
    run_fn: RunFn,
    paste_key_evdev: int = DEFAULT_PASTE_KEY_EVDEV,
) -> bool:
    cmd = build_paste_args(is_terminal, paste_key_evdev)
    env = os.environ.copy()
    if not env.get("YDOTOOL_SOCKET"):
        env["YDOTOOL_SOCKET"] = str(_ydotool_socket_path())
    try:
        res = run_fn(
            cmd,
            env=env,
            check=False,
            timeout=5,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            close_fds=True,
        )
        return res.returncode == 0
    except (OSError, subprocess.TimeoutExpired):
        return False


def run_hotkey(
    *,
    model: str = DEFAULT_MODEL,
    preview: bool = True,
    auto: bool = False,
    per_line: bool = True,
    host: str = DEFAULT_HOST,
    timeout: float = DEFAULT_TIMEOUT,
    keep_alive: str | int = DEFAULT_KEEP_ALIVE,
    use_hints: bool = True,
    paste_key_evdev: int = DEFAULT_PASTE_KEY_EVDEV,
    protected_terms: frozenset[str] | None = None,
    run_fn: RunFn = subprocess.run,
    correct_fn: Callable[..., str] = correct_text,
    active_class_fn: Callable[[RunFn], str] = get_active_window_class,
    sleep_fn: Callable[[float], None] = time.sleep,
) -> int:
    paste_key_evdev = validate_paste_key_evdev(paste_key_evdev)
    from_primary = False
    original: str | None = None
    active_class = ""
    try:
        if auto:
            # Capture active window before inference so mid-flight focus changes can't pick the wrong paste chord.
            active_class = active_class_fn(run_fn)
            original, _ = _read_selection(run_fn, primary=True)
            if original is not None:
                from_primary = True
            else:
                original, _ = _read_selection(run_fn, primary=False)
        else:
            original, _ = _read_selection(run_fn, primary=False)
    except OSError:
        _notify(run_fn, "wl-paste not found")
        return 1

    if original is None:
        _notify(run_fn, "No selected text or plain-text clipboard found")
        return 0

    notify_id: str | None = None
    t0 = time.monotonic()
    if auto:
        notify_id = _notify(run_fn, "Fixing text…", expire_ms=4000)

    stats = RunStats()
    corrected = correct_fn(
        original,
        model=model,
        host=host,
        timeout=timeout,
        keep_alive=keep_alive,
        use_hints=use_hints,
        per_line=per_line,
        protected_terms=protected_terms,
        stats=stats,
    )
    elapsed = time.monotonic() - t0

    if corrected == original:
        print(
            f"ka: class={active_class} primary={from_primary} len={len(original)} "
            f"changed=False elapsed={elapsed:.2f}s rejects={stats.reject_reasons}",
            file=sys.stderr,
        )
        _notify(run_fn, "No typo changes needed", expire_ms=1500, replace_id=notify_id)
        return 0

    if auto and from_primary:
        backup, has_non_text = _backup_clipboard(run_fn)
        if has_non_text:
            print(
                f"ka: class={active_class} primary=True len={len(original)} "
                f"changed=True skip=non_text_clipboard elapsed={elapsed:.2f}s",
                file=sys.stderr,
            )
            _notify(
                run_fn,
                "Clipboard holds non-text data; skipped auto-paste",
                replace_id=notify_id,
            )
            return 0
        if not active_class:
            copied = _write_sensitive_clipboard(corrected, run_fn)
            print(
                f"ka: class= primary=True len={len(original)} changed=True "
                f"fallback_copy={copied} elapsed={elapsed:.2f}s",
                file=sys.stderr,
            )
            if copied:
                _notify(
                    run_fn,
                    "Copied corrected text (Ctrl+V to paste)",
                    replace_id=notify_id,
                )
            return 0
        if not _write_sensitive_clipboard(corrected, run_fn):
            _notify(run_fn, "Failed to update clipboard", replace_id=notify_id)
            return 1
        # Wait for physical hotkey modifier release + clipboard owner settle.
        sleep_fn(0.20)
        term = is_terminal_class(active_class)
        pasted = _send_paste_chord(
            is_terminal=term,
            run_fn=run_fn,
            paste_key_evdev=paste_key_evdev,
        )
        print(
            f"ka: class={active_class} term={term} primary=True len={len(original)} "
            f"changed=True pasted={pasted} elapsed={elapsed:.2f}s",
            file=sys.stderr,
        )
        if not pasted:
            _notify(
                run_fn,
                "Copied corrected text (Ctrl+V to paste)",
                replace_id=notify_id,
            )
            return 0
        # Give slow Electron/Chromium apps time to read before restoring clipboard.
        sleep_fn(0.40)
        if backup is not None:
            _restore_clipboard(backup, run_fn)
        _notify(run_fn, "Fixed (Ctrl+Z to undo)", expire_ms=1500, replace_id=notify_id)
        return 0

    if preview:
        dlg_res = run_fn(
            [
                "kdialog",
                "--title",
                "Keyboard Autocorrect",
                "--yes-label",
                "Copy",
                "--no-label",
                "Cancel",
                "--yesno",
                format_preview(original, corrected),
            ],
            check=False,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            close_fds=True,
        )
        if dlg_res.returncode != 0:
            return 0

    if not _write_sensitive_clipboard(corrected, run_fn):
        _notify(run_fn, "Failed to update clipboard")
        return 1

    _notify(run_fn, "Copied corrected text (Ctrl+V to paste)")
    return 0


REQUIRED_BINARIES = (
    "wl-paste",
    "wl-copy",
    "ydotool",
    "qdbus6",
    "journalctl",
    "kdialog",
    "notify-send",
)
DOCTOR_HTTP_TIMEOUT_CAP = 5.0


def _runtime_dir() -> Path | None:
    uid = os.getuid()
    for raw in (os.environ.get("XDG_RUNTIME_DIR"), f"/run/user/{uid}"):
        if not raw:
            continue
        path = Path(raw)
        if not path.is_absolute():
            continue
        try:
            st = os.lstat(path)
        except OSError:
            continue
        if stat.S_ISDIR(st.st_mode) and st.st_uid == uid and (stat.S_IMODE(st.st_mode) & 0o077) == 0:
            return path
    return None


def _ydotool_socket_path() -> Path:
    if explicit := os.environ.get("YDOTOOL_SOCKET"):
        return Path(explicit)
    runtime = _runtime_dir() or Path(f"/run/user/{os.getuid()}")
    return runtime / ".ydotool_socket"


def _is_socket_path(path: Path) -> bool:
    try:
        return path.is_socket()
    except OSError:
        return False


def _get_json(url: str, timeout: float) -> dict:
    with urllib.request.urlopen(url, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8"))


def _model_present(models: list, target: str) -> bool:
    has_tag = ":" in target.rsplit("/", 1)[-1]
    candidates = {target} if has_tag else {target, f"{target}:latest"}
    for entry in models:
        if isinstance(entry, dict):
            for key in ("name", "model"):
                if entry.get(key) in candidates:
                    return True
    return False


def run_doctor(
    *,
    config_path: str | Path | None = None,
    no_user_config: bool = False,
    host: str | None = None,
    model: str | None = None,
    timeout: float | None = None,
    which_fn: Callable[[str], str | None] = shutil.which,
    socket_check_fn: Callable[[Path], bool] = _is_socket_path,
    http_get_fn: Callable[[str, float], dict] = _get_json,
    out: TextIO | None = None,
) -> int:
    stream = sys.stdout if out is None else out
    ok_all = True

    def report(name: str, ok: bool, detail: str) -> None:
        nonlocal ok_all
        if not ok:
            ok_all = False
        label = "OK" if ok else "FAIL"
        stream.write(f"[{label}] {name}: {detail}\n")

    try:
        cfg = load_config(config_path, no_user_config=no_user_config)
    except (ValueError, OSError) as exc:
        cfg = Config()
        report("config", False, str(exc))
    else:
        report("config", True, "defaults" if no_user_config else "ok")

    resolved_host: str | None = cfg.host
    resolved_model: str | None = cfg.model
    resolved_timeout = cfg.timeout
    if host is not None:
        try:
            resolved_host = validate_host(host)
        except ValueError as exc:
            resolved_host = None
            report("host", False, str(exc))
    if model is not None:
        try:
            resolved_model = validate_model(model)
        except ValueError as exc:
            resolved_model = None
            report("model", False, str(exc))
    if timeout is not None:
        try:
            resolved_timeout = validate_timeout(timeout)
        except ValueError as exc:
            report("timeout", False, str(exc))

    for binary in REQUIRED_BINARIES:
        found = which_fn(binary)
        report(binary, bool(found), found or "not found in PATH")

    sock = _ydotool_socket_path()
    sock_ok = socket_check_fn(sock)
    report("ydotool_socket", sock_ok, str(sock) if sock_ok else f"{sock} (missing or not a socket)")

    if resolved_host is None:
        return 1
    tags_url = f"{resolved_host.rstrip('/')}/api/tags"
    try:
        data = http_get_fn(tags_url, min(resolved_timeout, DOCTOR_HTTP_TIMEOUT_CAP))
    except (
        urllib.error.URLError,
        http.client.HTTPException,
        TimeoutError,
        OSError,
        ValueError,
    ) as exc:
        report("ollama", False, f"unreachable at {resolved_host} ({exc})")
    else:
        report("ollama", True, resolved_host)
        if resolved_model is not None:
            models = data.get("models") if isinstance(data, dict) else None
            found_model = isinstance(models, list) and _model_present(models, resolved_model)
            report(
                "model",
                found_model,
                resolved_model
                if found_model
                else f"{resolved_model} missing; run: ollama pull {resolved_model}",
            )
    return 0 if ok_all else 1


EXAMPLE_CONFIG_TOML = f"""\
# keyboard-autocorrect configuration
# Uncomment lines to override defaults.

# host = "{DEFAULT_HOST}"
# model = "{DEFAULT_MODEL}"
# timeout = {DEFAULT_TIMEOUT}
# keep_alive = "{DEFAULT_KEEP_ALIVE}"
# use_hints = true
# per_line = true
# preview = true
# paste_key_evdev = {DEFAULT_PASTE_KEY_EVDEV}
# extra_protected = ["myproject", "my product"]
"""

EXAMPLE_DICTIONARY_TXT = """\
# Extra terms never to alter (one term or phrase per line, case-insensitive).
# Lines starting with # are ignored.
# Multi-word phrases are passed to the system prompt; single words also
# suppress SymSpell hint suggestions.
#
# myproject
# my product
"""

EXAMPLE_DESKTOP_ENTRY = """\
# Optional KDE shortcut launcher template.
# Copy to ~/.local/share/applications/ or bind the Exec command directly
# in System Settings -> Keyboard -> Shortcuts.
# For source checkouts, replace Exec with:
#   /path/to/keyboard-autocorrect/scripts/autocorrect-hotkey --auto
[Desktop Entry]
Type=Application
Name=Keyboard Autocorrect
Exec=autocorrect-hotkey --auto
Terminal=false
NoDisplay=true
"""


def run_init(
    *,
    target_dir: Path | None = None,
    out: TextIO | None = None,
) -> int:
    stream = sys.stdout if out is None else out
    base = config_dir() if target_dir is None else target_dir
    try:
        base.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        stream.write(f"[FAIL] {base}: {exc}\n")
        return 1
    templates = (
        ("config.toml", EXAMPLE_CONFIG_TOML),
        ("dictionary.txt", EXAMPLE_DICTIONARY_TXT),
        ("keyboard-autocorrect.desktop", EXAMPLE_DESKTOP_ENTRY),
    )
    ok_all = True
    for filename, content in templates:
        path = base / filename
        try:
            with path.open("x", encoding="utf-8") as fh:
                fh.write(content)
        except FileExistsError:
            stream.write(f"[SKIP] {path} (already exists)\n")
        except OSError as exc:
            ok_all = False
            stream.write(f"[FAIL] {path}: {exc}\n")
        else:
            stream.write(f"[CREATE] {path}\n")
    return 0 if ok_all else 1


def _acquire_lock() -> object | None:
    runtime = _runtime_dir()
    lock_path = (
        runtime / "keyboard-autocorrect.lock"
        if runtime is not None
        else Path("/tmp") / f"keyboard-autocorrect-{os.getuid()}.lock"
    )
    fd = os.open(
        lock_path,
        os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW | os.O_NONBLOCK,
        0o600,
    )
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode) or st.st_uid != os.getuid():
            raise OSError(errno.EPERM, "unsafe lockfile", str(lock_path))
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        os.close(fd)
        return None
    except BaseException:
        os.close(fd)
        raise
    return os.fdopen(fd, "rb+")


def main() -> int:
    parser = argparse.ArgumentParser(description="KDE Wayland clipboard typo-correction hotkey.")
    parser.add_argument("--config", default=None)
    parser.add_argument("--no-user-config", action="store_true")
    parser.add_argument("--model", default=None)
    parser.add_argument("--host", default=None)
    parser.add_argument("--timeout", type=float, default=None)
    parser.add_argument("--keep-alive", default=None)
    parser.add_argument(
        "--auto",
        action="store_true",
        help="Read PRIMARY selection and paste fix in place via ydotool.",
    )
    parser.add_argument(
        "--preview", action=argparse.BooleanOptionalAction, default=None
    )
    parser.add_argument(
        "--hints", action=argparse.BooleanOptionalAction, default=None
    )
    parser.add_argument(
        "--per-line", action=argparse.BooleanOptionalAction, default=None
    )
    parser.add_argument(
        "--paragraphs",
        action="store_true",
        help="Chunk on blank lines instead of every newline.",
    )
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument(
        "--doctor",
        action="store_true",
        help="Check required binaries, ydotool socket, config, and Ollama model.",
    )
    mode.add_argument(
        "--init",
        action="store_true",
        help="Write example config.toml, dictionary.txt, and .desktop snippet without overwriting.",
    )
    args = parser.parse_args()

    if args.doctor:
        return run_doctor(
            config_path=args.config,
            no_user_config=args.no_user_config,
            host=args.host,
            model=args.model,
            timeout=args.timeout,
        )
    if args.init:
        return run_init()

    cfg = load_config(args.config, no_user_config=args.no_user_config)
    keep_alive: str | int = (
        parse_keep_alive(args.keep_alive)
        if args.keep_alive is not None
        else cfg.keep_alive
    )
    per_line = resolve_per_line(cfg.per_line, args.per_line, args.paragraphs)
    timeout = validate_timeout(args.timeout) if args.timeout is not None else cfg.timeout
    host = validate_host(args.host) if args.host is not None else cfg.host
    model = validate_model(args.model) if args.model is not None else cfg.model

    lock_fh = _acquire_lock()
    if lock_fh is None:
        return 0
    try:
        return run_hotkey(
            model=model,
            host=host,
            timeout=timeout,
            keep_alive=keep_alive,
            use_hints=args.hints if args.hints is not None else cfg.use_hints,
            preview=args.preview if args.preview is not None else cfg.preview,
            auto=args.auto,
            per_line=per_line,
            paste_key_evdev=cfg.paste_key_evdev,
            protected_terms=cfg.protected_terms,
        )
    finally:
        lock_fh.close()


if __name__ == "__main__":
    raise SystemExit(main())
