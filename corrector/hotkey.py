#!/usr/bin/env python3
import argparse
import difflib
import fcntl
import html
import os
import subprocess
import sys
import tempfile
import time
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from corrector.config import (
    DEFAULT_HOST,
    DEFAULT_KEEP_ALIVE,
    DEFAULT_MODEL,
    DEFAULT_TIMEOUT,
    load_config,
    parse_keep_alive,
    resolve_per_line,
    validate_host,
    validate_model,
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
PASTE_GUI_ARGS = ["ydotool", "key", "--key-delay", "25", "29:1", "47:1", "47:0", "29:0"]
PASTE_TERM_ARGS = [
    "ydotool", "key", "--key-delay", "25",
    "29:1", "42:1", "47:1", "47:0", "42:0", "29:0",
]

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
) -> bool:
    cmd = PASTE_TERM_ARGS if is_terminal else PASTE_GUI_ARGS
    env = os.environ.copy()
    runtime = env.get("XDG_RUNTIME_DIR") or f"/run/user/{os.getuid()}"
    env.setdefault("YDOTOOL_SOCKET", f"{runtime}/.ydotool_socket")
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
    protected_terms: frozenset[str] | None = None,
    run_fn: RunFn = subprocess.run,
    correct_fn: Callable[..., str] = correct_text,
    active_class_fn: Callable[[RunFn], str] = get_active_window_class,
    sleep_fn: Callable[[float], None] = time.sleep,
) -> int:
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
        pasted = _send_paste_chord(is_terminal=term, run_fn=run_fn)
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


def _acquire_lock() -> object | None:
    runtime = os.environ.get("XDG_RUNTIME_DIR") or "/tmp"
    lock_path = Path(runtime) / "keyboard-autocorrect.lock"
    fh = lock_path.open("a", encoding="utf-8")
    try:
        fcntl.flock(fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        fh.close()
        return None
    return fh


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
    args = parser.parse_args()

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
            protected_terms=cfg.protected_terms,
        )
    finally:
        lock_fh.close()


if __name__ == "__main__":
    raise SystemExit(main())
