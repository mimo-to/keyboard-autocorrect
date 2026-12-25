import io
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from corrector import hotkey
from corrector.hotkey import (
    PASTE_GUI_ARGS,
    PASTE_TERM_ARGS,
    format_preview,
    is_terminal_class,
    pick_text_mime,
    run_hotkey,
)


def _cp(returncode: int = 0, stdout: str | bytes = "") -> subprocess.CompletedProcess:
    return subprocess.CompletedProcess(args=[], returncode=returncode, stdout=stdout, stderr="")


class HotkeyTest(unittest.TestCase):
    def test_pick_text_mime_prefers_utf8(self) -> None:
        self.assertEqual(
            pick_text_mime("image/png\ntext/plain\ntext/plain;charset=utf-8\n"),
            "text/plain;charset=utf-8",
        )
        self.assertEqual(pick_text_mime("text/plain\n"), "text/plain")
        self.assertIsNone(pick_text_mime("image/png\napplication/octet-stream\n"))

    def test_terminal_class_detection(self) -> None:
        self.assertTrue(is_terminal_class("org.kde.konsole"))
        self.assertTrue(is_terminal_class("kitty"))
        self.assertTrue(is_terminal_class("Alacritty"))
        self.assertFalse(is_terminal_class("firefox"))
        self.assertFalse(is_terminal_class("code"))

    def test_skips_non_text_clipboard(self) -> None:
        calls: list[list[str]] = []

        def fake_run(cmd: list[str], **kwargs) -> subprocess.CompletedProcess:
            calls.append(cmd)
            if cmd[:2] == ["wl-paste", "--list-types"]:
                return _cp(0, "image/png\n")
            return _cp(0, "")

        self.assertEqual(run_hotkey(run_fn=fake_run), 0)
        self.assertFalse(any(c[0] == "wl-copy" for c in calls))

    def test_copies_with_sensitive_and_close_fds_on_accept(self) -> None:
        calls: list[tuple[list[str], dict]] = []

        def fake_run(cmd: list[str], **kwargs) -> subprocess.CompletedProcess:
            calls.append((cmd, kwargs))
            if cmd[:2] == ["wl-paste", "--list-types"]:
                return _cp(0, "text/plain;charset=utf-8\n")
            if cmd[0] == "wl-paste":
                return _cp(0, "teh typo")
            if cmd[0] == "kdialog":
                return _cp(0, "")
            return _cp(0, "")

        rc = run_hotkey(run_fn=fake_run, correct_fn=lambda text, **_: "the typo")
        self.assertEqual(rc, 0)
        copy_calls = [(c, kw) for c, kw in calls if c[0] == "wl-copy"]
        self.assertEqual(len(copy_calls), 1)
        cmd, kw = copy_calls[0]
        self.assertIn("--sensitive", cmd)
        self.assertEqual(kw["input"], "the typo")
        self.assertTrue(kw["close_fds"])
        self.assertEqual(kw["stdout"], subprocess.DEVNULL)
        self.assertEqual(kw["stderr"], subprocess.DEVNULL)

    def test_auto_mode_pastes_primary_and_restores_clipboard(self) -> None:
        calls: list[tuple[list[str], dict]] = []
        sleeps: list[float] = []

        def fake_run(cmd: list[str], **kwargs) -> subprocess.CompletedProcess:
            calls.append((cmd, kwargs))
            if cmd[:3] == ["wl-paste", "--primary", "--list-types"]:
                return _cp(0, "text/plain;charset=utf-8\n")
            if cmd[:2] == ["wl-paste", "--primary"]:
                return _cp(0, "teh typo")
            if cmd[:2] == ["wl-paste", "--list-types"]:
                return _cp(0, "text/plain;charset=utf-8\n")
            if cmd[0] == "wl-paste":
                return _cp(0, b"old clipboard")
            return _cp(0, "")

        rc = run_hotkey(
            auto=True,
            run_fn=fake_run,
            correct_fn=lambda text, **_: "the typo",
            active_class_fn=lambda _fn: "firefox",
            sleep_fn=sleeps.append,
        )
        self.assertEqual(rc, 0)
        self.assertEqual(sleeps, [0.20, 0.40])
        ydo = [c for c, _ in calls if c[0] == "ydotool"]
        self.assertEqual(ydo, [PASTE_GUI_ARGS])
        copies = [(c, kw["input"]) for c, kw in calls if c[0] == "wl-copy"]
        self.assertEqual(len(copies), 2)
        self.assertIn("--sensitive", copies[0][0])
        self.assertEqual(copies[0][1], "the typo")
        self.assertNotIn("--sensitive", copies[1][0])
        self.assertEqual(copies[1][1], b"old clipboard")

    def test_auto_mode_skips_overwrite_when_clipboard_has_image(self) -> None:
        calls: list[list[str]] = []

        def fake_run(cmd: list[str], **kwargs) -> subprocess.CompletedProcess:
            calls.append(cmd)
            if cmd[:3] == ["wl-paste", "--primary", "--list-types"]:
                return _cp(0, "text/plain\n")
            if cmd[:2] == ["wl-paste", "--primary"]:
                return _cp(0, "teh typo")
            if cmd[:2] == ["wl-paste", "--list-types"]:
                return _cp(0, "image/png\n")
            return _cp(0, "")

        rc = run_hotkey(
            auto=True,
            run_fn=fake_run,
            correct_fn=lambda text, **_: "the typo",
            active_class_fn=lambda _fn: "firefox",
            sleep_fn=lambda _s: None,
        )
        self.assertEqual(rc, 0)
        self.assertFalse(any(c[0] in ("wl-copy", "ydotool") for c in calls))

    def test_auto_mode_falls_back_to_copy_when_active_window_unknown(self) -> None:
        calls: list[list[str]] = []

        def fake_run(cmd: list[str], **kwargs) -> subprocess.CompletedProcess:
            calls.append(cmd)
            if cmd[:3] == ["wl-paste", "--primary", "--list-types"]:
                return _cp(0, "text/plain\n")
            if cmd[:2] == ["wl-paste", "--primary"]:
                return _cp(0, "teh typo")
            if cmd[:2] == ["wl-paste", "--list-types"]:
                return _cp(1, "")
            return _cp(0, "")

        rc = run_hotkey(
            auto=True,
            run_fn=fake_run,
            correct_fn=lambda text, **_: "the typo",
            active_class_fn=lambda _fn: "",
            sleep_fn=lambda _s: None,
        )
        self.assertEqual(rc, 0)
        self.assertFalse(any(c[0] == "ydotool" for c in calls))
        self.assertTrue(any(c[0] == "wl-copy" for c in calls))

    def test_auto_mode_uses_ctrl_shift_v_in_terminal_and_never_restores_empty(self) -> None:
        calls: list[tuple[list[str], dict]] = []

        def fake_run(cmd: list[str], **kwargs) -> subprocess.CompletedProcess:
            calls.append((cmd, kwargs))
            if cmd[:3] == ["wl-paste", "--primary", "--list-types"]:
                return _cp(0, "text/plain\n")
            if cmd[:2] == ["wl-paste", "--primary"]:
                return _cp(0, "teh typo")
            if cmd[:2] == ["wl-paste", "--list-types"]:
                return _cp(1, "")
            return _cp(0, "")

        rc = run_hotkey(
            auto=True,
            run_fn=fake_run,
            correct_fn=lambda text, **_: "the typo",
            active_class_fn=lambda _fn: "org.kde.konsole",
            sleep_fn=lambda _s: None,
        )
        self.assertEqual(rc, 0)
        ydo = [c for c, _ in calls if c[0] == "ydotool"]
        self.assertEqual(ydo, [PASTE_TERM_ARGS])
        copies = [kw["input"] for c, kw in calls if c[0] == "wl-copy"]
        self.assertEqual(copies, ["the typo"])

    def test_auto_mode_falls_back_to_copy_on_ydotool_failure(self) -> None:
        calls: list[list[str]] = []

        def fake_run(cmd: list[str], **kwargs) -> subprocess.CompletedProcess:
            calls.append(cmd)
            if cmd[:3] == ["wl-paste", "--primary", "--list-types"]:
                return _cp(0, "text/plain\n")
            if cmd[:2] == ["wl-paste", "--primary"]:
                return _cp(0, "teh typo")
            if cmd[0] == "ydotool":
                return _cp(1, "")
            return _cp(0, "")

        rc = run_hotkey(
            auto=True,
            run_fn=fake_run,
            correct_fn=lambda text, **_: "the typo",
            active_class_fn=lambda _fn: "firefox",
            sleep_fn=lambda _s: None,
        )
        self.assertEqual(rc, 0)
        self.assertTrue(any(c[0] == "notify-send" and "Ctrl+V" in c[-1] for c in calls))

    def test_cancel_leaves_clipboard_untouched(self) -> None:
        calls: list[list[str]] = []

        def fake_run(cmd: list[str], **kwargs) -> subprocess.CompletedProcess:
            calls.append(cmd)
            if cmd[:2] == ["wl-paste", "--list-types"]:
                return _cp(0, "text/plain\n")
            if cmd[0] == "wl-paste":
                return _cp(0, "teh typo")
            if cmd[0] == "kdialog":
                return _cp(1, "")
            return _cp(0, "")

        rc = run_hotkey(run_fn=fake_run, correct_fn=lambda text, **_: "the typo")
        self.assertEqual(rc, 0)
        self.assertFalse(any(c[0] == "wl-copy" for c in calls))

    def test_no_change_skips_dialog_and_copy(self) -> None:
        calls: list[list[str]] = []

        def fake_run(cmd: list[str], **kwargs) -> subprocess.CompletedProcess:
            calls.append(cmd)
            if cmd[:2] == ["wl-paste", "--list-types"]:
                return _cp(0, "text/plain\n")
            if cmd[0] == "wl-paste":
                return _cp(0, "Clean text.")
            return _cp(0, "")

        rc = run_hotkey(run_fn=fake_run, correct_fn=lambda text, **_: text)
        self.assertEqual(rc, 0)
        self.assertFalse(any(c[0] in ("kdialog", "wl-copy") for c in calls))

    def test_run_hotkey_forwards_config_kwargs(self) -> None:
        captured: dict = {}

        def fake_run(cmd: list[str], **kwargs) -> subprocess.CompletedProcess:
            if cmd[:2] == ["wl-paste", "--list-types"]:
                return _cp(0, "text/plain;charset=utf-8\n")
            if cmd[0] == "wl-paste":
                return _cp(0, "teh typo")
            return _cp(0, "")

        def fake_correct(text, **kwargs):
            captured.update(kwargs)
            return "the typo"

        terms = frozenset({"customterm", "my phrase"})
        rc = run_hotkey(
            run_fn=fake_run,
            correct_fn=fake_correct,
            preview=False,
            host="http://127.0.0.1:9999",
            model="cfg-model",
            timeout=3.5,
            keep_alive=120,
            use_hints=False,
            per_line=False,
            protected_terms=terms,
        )
        self.assertEqual(rc, 0)
        self.assertEqual(captured["host"], "http://127.0.0.1:9999")
        self.assertEqual(captured["model"], "cfg-model")
        self.assertEqual(captured["timeout"], 3.5)
        self.assertEqual(captured["keep_alive"], 120)
        self.assertFalse(captured["use_hints"])
        self.assertFalse(captured["per_line"])
        self.assertEqual(captured["protected_terms"], terms)

    def _run_main(self, argv: list[str]) -> tuple[int, dict]:
        captured: dict = {}

        def fake_run_hotkey(**kwargs):
            captured.update(kwargs)
            return 0

        with (
            mock.patch.object(sys, "argv", ["hotkey.py", *argv]),
            mock.patch.object(hotkey, "_acquire_lock", lambda: io.StringIO("")),
            mock.patch.object(hotkey, "run_hotkey", fake_run_hotkey),
        ):
            rc = hotkey.main()
        return rc, captured

    def test_main_loads_config_without_clobbering(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            cfg_path = Path(td) / "config.toml"
            cfg_path.write_text(
                'host = "http://127.0.0.1:9999"\nmodel = "cfg-model"\ntimeout = 4\n'
                'keep_alive = 60\nuse_hints = false\nper_line = true\npreview = false\n'
                'extra_protected = ["CustomTerm"]\n',
                encoding="utf-8",
            )
            rc, captured = self._run_main(["--config", str(cfg_path)])
            self.assertEqual(rc, 0)
            self.assertEqual(captured["host"], "http://127.0.0.1:9999")
            self.assertEqual(captured["model"], "cfg-model")
            self.assertEqual(captured["timeout"], 4.0)
            self.assertEqual(captured["keep_alive"], 60)
            self.assertFalse(captured["use_hints"])
            self.assertTrue(captured["per_line"])
            self.assertFalse(captured["preview"])
            self.assertIn("customterm", captured["protected_terms"])

    def test_main_cli_overrides_config(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            cfg_path = Path(td) / "config.toml"
            cfg_path.write_text(
                'host = "http://127.0.0.1:9999"\nmodel = "cfg-model"\ntimeout = 4\n'
                'keep_alive = 60\nuse_hints = false\nper_line = true\npreview = true\n',
                encoding="utf-8",
            )
            _, captured = self._run_main(
                [
                    "--config", str(cfg_path),
                    "--model", "cli-model",
                    "--host", "http://127.0.0.1:1111",
                    "--timeout", "1.5",
                    "--keep-alive", "9m",
                    "--hints",
                    "--no-preview",
                    "--paragraphs",
                ]
            )
            self.assertEqual(captured["model"], "cli-model")
            self.assertEqual(captured["host"], "http://127.0.0.1:1111")
            self.assertEqual(captured["timeout"], 1.5)
            self.assertEqual(captured["keep_alive"], "9m")
            self.assertTrue(captured["use_hints"])
            self.assertFalse(captured["preview"])
            self.assertFalse(captured["per_line"])

    def test_main_no_user_config_defaults(self) -> None:
        _, captured = self._run_main(["--no-user-config", "--no-per-line", "--no-hints"])
        self.assertEqual(captured["model"], hotkey.DEFAULT_MODEL)
        self.assertEqual(captured["host"], hotkey.DEFAULT_HOST)
        self.assertEqual(captured["timeout"], hotkey.DEFAULT_TIMEOUT)
        self.assertEqual(captured["keep_alive"], hotkey.DEFAULT_KEEP_ALIVE)
        self.assertFalse(captured["per_line"])
        self.assertFalse(captured["use_hints"])
        self.assertTrue(captured["preview"])
        self.assertIn("nah", captured["protected_terms"])

    def test_main_keep_alive_minus_one_passes_int(self) -> None:
        _, captured = self._run_main(["--no-user-config", "--keep-alive", "-1"])
        self.assertEqual(captured["keep_alive"], -1)

    def test_main_invalid_cli_values_raise(self) -> None:
        for argv in (
            ["--no-user-config", "--timeout", "0"],
            ["--no-user-config", "--timeout", "nan"],
            ["--no-user-config", "--timeout", "inf"],
            ["--no-user-config", "--host", "file:///etc/passwd"],
            ["--no-user-config", "--host", "  "],
            ["--no-user-config", "--model", "  "],
            ["--no-user-config", "--keep-alive", "-2"],
            ["--no-user-config", "--keep-alive", "  "],
        ):
            with self.subTest(argv=argv), self.assertRaises(ValueError):
                self._run_main(argv)

    def test_preview_truncates_and_escapes_html(self) -> None:
        long_text = "a" * 2000
        preview = format_preview(long_text, long_text)
        self.assertIn("[truncated]", preview)
        escaped = format_preview("if x < 5 & y > 2", "if x < 5 and y > 2")
        self.assertIn("&lt; 5 &amp; y &gt; 2", escaped)
        self.assertTrue(escaped.startswith("<html><body><pre>"))


if __name__ == "__main__":
    unittest.main()
