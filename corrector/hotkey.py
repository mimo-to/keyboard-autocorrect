#!/usr/bin/env python3
import argparse
import difflib
import fcntl
import html
import os
import subprocess
from collections.abc import Callable
from pathlib import Path

from corrector.pipeline import DEFAULT_MODEL, RunStats, correct_text

TEXT_MIME_ORDER = ("text/plain;charset=utf-8", "text/plain")
MAX_PREVIEW_CHARS = 1500

RunFn = Callable[..., subprocess.CompletedProcess[str]]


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


def _notify(run_fn: RunFn, message: str) -> None:
    try:
        run_fn(
            ["notify-send", "--app-name=keyboard-autocorrect", "Autocorrect", message],
            check=False,
            timeout=5,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            close_fds=True,
        )
    except (OSError, subprocess.TimeoutExpired):
        pass


def _write_sensitive_clipboard(text: str, run_fn: RunFn) -> bool:
    # DEVNULL + close_fds ensures the wl-copy daemon never inherits the flock FD.
    res = run_fn(
        ["wl-copy", "--sensitive", "--type", "text/plain;charset=utf-8"],
        input=text,
        text=True,
        check=False,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        close_fds=True,
    )
    return res.returncode == 0


def run_hotkey(
    *,
    model: str = DEFAULT_MODEL,
    preview: bool = True,
    per_line: bool = True,
    run_fn: RunFn = subprocess.run,
    correct_fn: Callable[..., str] = correct_text,
) -> int:
    try:
        types_res = run_fn(
            ["wl-paste", "--list-types"],
            capture_output=True,
            text=True,
            check=False,
            close_fds=True,
        )
    except OSError:
        _notify(run_fn, "wl-paste not found")
        return 1

    if types_res.returncode != 0:
        _notify(run_fn, "Clipboard is empty or unreadable")
        return 0

    mime = pick_text_mime(types_res.stdout)
    if mime is None:
        _notify(run_fn, "Clipboard has no plain text")
        return 0

    paste_res = run_fn(
        ["wl-paste", "--no-newline", "--type", mime],
        capture_output=True,
        text=True,
        check=False,
        close_fds=True,
    )
    if paste_res.returncode != 0 or not paste_res.stdout.strip():
        _notify(run_fn, "Clipboard text is empty")
        return 0

    original = paste_res.stdout
    stats = RunStats()
    corrected = correct_fn(original, model=model, per_line=per_line, stats=stats)

    if corrected == original:
        _notify(run_fn, "No typo changes needed")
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
    parser.add_argument("--model", default=DEFAULT_MODEL)
    parser.add_argument("--no-preview", action="store_true", help="Copy without kdialog preview.")
    parser.add_argument(
        "--paragraphs",
        action="store_true",
        help="Chunk on blank lines instead of every newline.",
    )
    args = parser.parse_args()

    lock_fh = _acquire_lock()
    if lock_fh is None:
        return 0
    try:
        return run_hotkey(
            model=args.model,
            preview=not args.no_preview,
            per_line=not args.paragraphs,
        )
    finally:
        lock_fh.close()


if __name__ == "__main__":
    raise SystemExit(main())
