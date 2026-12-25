import errno
import io
import os
import stat
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from corrector import hotkey
from corrector.config import Config, load_config
from corrector.hotkey import (
    PASTE_GUI_ARGS,
    PASTE_TERM_ARGS,
    format_preview,
    is_terminal_class,
    pick_text_mime,
    run_doctor,
    run_hotkey,
    run_init,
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

    def test_auto_mode_and_main_honors_paste_key_evdev_override(self) -> None:
        self.assertEqual(hotkey.build_paste_args(False), PASTE_GUI_ARGS)
        self.assertEqual(hotkey.build_paste_args(True), PASTE_TERM_ARGS)
        self.assertEqual(
            hotkey.build_paste_args(False, 30),
            ["ydotool", "key", "--key-delay", "25", "29:1", "30:1", "30:0", "29:0"],
        )
        self.assertEqual(
            hotkey.build_paste_args(True, 30),
            ["ydotool", "key", "--key-delay", "25", "29:1", "42:1", "30:1", "30:0", "42:0", "29:0"],
        )
        with self.assertRaises(ValueError):
            hotkey.build_paste_args(False, 0)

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
            paste_key_evdev=30,
            run_fn=fake_run,
            correct_fn=lambda text, **_: "the typo",
            active_class_fn=lambda _fn: "firefox",
            sleep_fn=lambda _s: None,
        )
        self.assertEqual(rc, 0)
        ydo = [c for c in calls if c[0] == "ydotool"]
        self.assertEqual(
            ydo,
            [["ydotool", "key", "--key-delay", "25", "29:1", "30:1", "30:0", "29:0"]],
        )

        with tempfile.TemporaryDirectory() as td:
            cfg_path = Path(td) / "config.toml"
            cfg_path.write_text("paste_key_evdev = 30\n", encoding="utf-8")
            _, captured = self._run_main(["--config", str(cfg_path)])
            self.assertEqual(captured["paste_key_evdev"], 30)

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


class DoctorInitTest(unittest.TestCase):
    def test_run_doctor_all_ok(self) -> None:
        buf = io.StringIO()
        requested_urls: list[tuple[str, float]] = []

        def fake_get(url: str, timeout: float) -> dict:
            requested_urls.append((url, timeout))
            return {"models": [{"name": "qwen3:1.7b", "model": "qwen3:1.7b"}]}

        rc = run_doctor(
            no_user_config=True,
            which_fn=lambda name: f"/usr/bin/{name}",
            socket_check_fn=lambda _path: True,
            http_get_fn=fake_get,
            out=buf,
        )
        self.assertEqual(rc, 0)
        self.assertEqual(len(requested_urls), 1)
        self.assertEqual(requested_urls[0][0], "http://127.0.0.1:11434/api/tags")
        output = buf.getvalue()
        self.assertIn("[OK]", output)
        self.assertNotIn("[FAIL]", output)
        for name in (
            "config",
            "wl-paste",
            "wl-copy",
            "ydotool",
            "ydotool_socket",
            "qdbus6",
            "journalctl",
            "kdialog",
            "notify-send",
            "ollama",
            "model",
        ):
            self.assertIn(name, output)

    def test_run_doctor_reports_missing_binary_and_socket(self) -> None:
        buf = io.StringIO()
        seen_sock: list[Path] = []

        def fake_sock(path: Path) -> bool:
            seen_sock.append(path)
            return False

        with mock.patch.dict(
            "os.environ", {"YDOTOOL_SOCKET": "/tmp/custom-ydotool.sock"}, clear=False
        ):
            rc = run_doctor(
                no_user_config=True,
                which_fn=lambda name: None if name == "ydotool" else f"/usr/bin/{name}",
                socket_check_fn=fake_sock,
                http_get_fn=lambda _url, _t: {"models": [{"name": "qwen3:1.7b"}]},
                out=buf,
            )
        self.assertEqual(rc, 1)
        self.assertEqual(seen_sock, [Path("/tmp/custom-ydotool.sock")])
        output = buf.getvalue()
        self.assertIn("[FAIL] ydotool: not found in PATH", output)
        self.assertIn("[FAIL] ydotool_socket: /tmp/custom-ydotool.sock (missing or not a socket)", output)
        self.assertIn("[OK] ollama:", output)

    def test_run_doctor_handles_ollama_down(self) -> None:
        buf = io.StringIO()

        def fail_get(_url: str, _t: float) -> dict:
            raise OSError("connection refused")

        rc = run_doctor(
            no_user_config=True,
            which_fn=lambda name: f"/usr/bin/{name}",
            socket_check_fn=lambda _path: True,
            http_get_fn=fail_get,
            out=buf,
        )
        self.assertEqual(rc, 1)
        output = buf.getvalue()
        self.assertIn("[FAIL] ollama:", output)
        self.assertIn("connection refused", output)
        self.assertNotIn("[FAIL] model:", output)

    def test_run_doctor_reports_missing_model_and_matches_latest(self) -> None:
        buf = io.StringIO()
        rc = run_doctor(
            no_user_config=True,
            model="other:3b",
            which_fn=lambda name: f"/usr/bin/{name}",
            socket_check_fn=lambda _path: True,
            http_get_fn=lambda _url, _t: {"models": [{"name": "qwen3:1.7b"}]},
            out=buf,
        )
        self.assertEqual(rc, 1)
        output = buf.getvalue()
        self.assertIn("[OK] ollama:", output)
        self.assertIn("[FAIL] model: other:3b missing; run: ollama pull other:3b", output)

        buf2 = io.StringIO()
        rc2 = run_doctor(
            no_user_config=True,
            model="llama3",
            which_fn=lambda name: f"/usr/bin/{name}",
            socket_check_fn=lambda _path: True,
            http_get_fn=lambda _url, _t: {"models": [{"name": "llama3:latest"}]},
            out=buf2,
        )
        self.assertEqual(rc2, 0)
        self.assertIn("[OK] model: llama3", buf2.getvalue())

        buf3 = io.StringIO()
        rc3 = run_doctor(
            no_user_config=True,
            model="localhost:5000/org/model",
            which_fn=lambda name: f"/usr/bin/{name}",
            socket_check_fn=lambda _path: True,
            http_get_fn=lambda _url, _t: {"models": [{"name": "localhost:5000/org/model:latest"}]},
            out=buf3,
        )
        self.assertEqual(rc3, 0)
        self.assertIn("[OK] model: localhost:5000/org/model", buf3.getvalue())

        buf4 = io.StringIO()
        rc4 = run_doctor(
            no_user_config=True,
            timeout=-1.0,
            which_fn=lambda name: f"/usr/bin/{name}",
            socket_check_fn=lambda _path: True,
            http_get_fn=lambda _url, _t: [],
            out=buf4,
        )
        self.assertEqual(rc4, 1)
        out4 = buf4.getvalue()
        self.assertIn("[FAIL] timeout:", out4)
        self.assertIn("[FAIL] model:", out4)

    def test_run_doctor_reports_invalid_config_and_continues(self) -> None:
        buf = io.StringIO()
        with tempfile.TemporaryDirectory() as td:
            bad = Path(td) / "config.toml"
            bad.write_text("timeout = [unclosed\n", encoding="utf-8")
            rc = run_doctor(
                config_path=bad,
                which_fn=lambda name: f"/usr/bin/{name}",
                socket_check_fn=lambda _path: True,
                http_get_fn=lambda _url, _t: {"models": [{"name": "qwen3:1.7b"}]},
                out=buf,
            )
        self.assertEqual(rc, 1)
        output = buf.getvalue()
        self.assertIn("[FAIL] config:", output)
        self.assertIn("[OK] wl-paste:", output)
        self.assertIn("[OK] ollama:", output)

    def test_run_doctor_invalid_host_override_skips_probe(self) -> None:
        buf = io.StringIO()
        called = False

        def fake_get(_url: str, _t: float) -> dict:
            nonlocal called
            called = True
            return {"models": []}

        rc = run_doctor(
            no_user_config=True,
            host="file:///etc/passwd",
            model="  ",
            which_fn=lambda name: f"/usr/bin/{name}",
            socket_check_fn=lambda _path: True,
            http_get_fn=fake_get,
            out=buf,
        )
        self.assertEqual(rc, 1)
        self.assertFalse(called)
        output = buf.getvalue()
        self.assertIn("[FAIL] host:", output)
        self.assertIn("[FAIL] model:", output)

    def test_run_init_creates_templates_without_overwriting(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            target = Path(td) / "keyboard-autocorrect"
            buf = io.StringIO()
            rc = run_init(target_dir=target, out=buf)
            self.assertEqual(rc, 0)
            cfg_file = target / "config.toml"
            dict_file = target / "dictionary.txt"
            desktop_file = target / "keyboard-autocorrect.desktop"
            self.assertTrue(cfg_file.is_file())
            self.assertTrue(dict_file.is_file())
            self.assertTrue(desktop_file.is_file())
            self.assertEqual(load_config(cfg_file), Config())
            desktop_text = desktop_file.read_text(encoding="utf-8")
            self.assertIn("[Desktop Entry]", desktop_text)
            self.assertIn("autocorrect-hotkey --auto", desktop_text)

            cfg_file.write_text('model = "custom:1b"\n', encoding="utf-8")
            buf2 = io.StringIO()
            rc2 = run_init(target_dir=target, out=buf2)
            self.assertEqual(rc2, 0)
            self.assertEqual(cfg_file.read_text(encoding="utf-8"), 'model = "custom:1b"\n')
            self.assertIn("[SKIP]", buf2.getvalue())

            blocker = Path(td) / "not-a-dir"
            blocker.write_text("file", encoding="utf-8")
            buf3 = io.StringIO()
            rc3 = run_init(target_dir=blocker, out=buf3)
            self.assertEqual(rc3, 1)
            self.assertIn("[FAIL]", buf3.getvalue())

    def test_main_dispatches_doctor_and_init_without_lock(self) -> None:
        doctor_calls: list[dict] = []
        init_calls: int = 0

        def fake_doctor(**kwargs) -> int:
            doctor_calls.append(kwargs)
            return 1

        def fake_init(**kwargs) -> int:
            nonlocal init_calls
            init_calls += 1
            return 0

        def fail_lock():
            raise AssertionError("lock should not be acquired")

        with (
            mock.patch.object(
                sys,
                "argv",
                [
                    "hotkey.py",
                    "--doctor",
                    "--no-user-config",
                    "--host",
                    "http://127.0.0.1:9999",
                    "--model",
                    "demo:1b",
                    "--timeout",
                    "2.5",
                ],
            ),
            mock.patch.object(hotkey, "_acquire_lock", fail_lock),
            mock.patch.object(hotkey, "run_doctor", fake_doctor),
            mock.patch.object(hotkey, "run_init", fake_init),
        ):
            self.assertEqual(hotkey.main(), 1)

        self.assertEqual(len(doctor_calls), 1)
        self.assertTrue(doctor_calls[0]["no_user_config"])
        self.assertEqual(doctor_calls[0]["host"], "http://127.0.0.1:9999")
        self.assertEqual(doctor_calls[0]["model"], "demo:1b")
        self.assertEqual(doctor_calls[0]["timeout"], 2.5)
        self.assertEqual(init_calls, 0)

        with (
            mock.patch.object(sys, "argv", ["hotkey.py", "--init"]),
            mock.patch.object(hotkey, "_acquire_lock", fail_lock),
            mock.patch.object(hotkey, "run_doctor", fake_doctor),
            mock.patch.object(hotkey, "run_init", fake_init),
        ):
            self.assertEqual(hotkey.main(), 0)
        self.assertEqual(init_calls, 1)


class LockHardeningTest(unittest.TestCase):
    def test_acquire_lock_rejects_symlink_and_handles_contention(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            rt = Path(td)
            target = rt / "real-target"
            target.write_text("untouched", encoding="utf-8")
            (rt / "keyboard-autocorrect.lock").symlink_to(target)
            with mock.patch.dict(os.environ, {"XDG_RUNTIME_DIR": td}):
                with self.assertRaises(OSError) as ctx:
                    hotkey._acquire_lock()
            self.assertEqual(ctx.exception.errno, errno.ELOOP)
            self.assertEqual(target.read_text(encoding="utf-8"), "untouched")

        with tempfile.TemporaryDirectory() as td:
            with mock.patch.dict(os.environ, {"XDG_RUNTIME_DIR": td}):
                fh1 = hotkey._acquire_lock()
                self.assertIsNotNone(fh1)
                try:
                    lock_path = Path(td) / "keyboard-autocorrect.lock"
                    self.assertEqual(stat.S_IMODE(lock_path.stat().st_mode), 0o600)
                    self.assertIsNone(hotkey._acquire_lock())
                finally:
                    fh1.close()

    def test_acquire_lock_rejects_fifo(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            os.mkfifo(Path(td) / "keyboard-autocorrect.lock")
            with mock.patch.dict(os.environ, {"XDG_RUNTIME_DIR": td}):
                with self.assertRaises(OSError) as ctx:
                    hotkey._acquire_lock()
            self.assertEqual(ctx.exception.errno, errno.EPERM)

    def test_runtime_dir_rejects_relative_symlink_and_loose_mode(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            cwd = os.getcwd()
            os.chdir(td)
            try:
                rel = Path(td) / "rel-rt"
                rel.mkdir(mode=0o700)
                link = Path(td) / "link-rt"
                link.symlink_to(rel)
                loose = Path(td) / "loose-rt"
                loose.mkdir(mode=0o755)
                loose.chmod(0o755)
                for bad in ("rel-rt", str(link), str(loose)):
                    with self.subTest(bad=bad), mock.patch.dict(
                        os.environ, {"XDG_RUNTIME_DIR": bad}
                    ):
                        resolved = hotkey._runtime_dir()
                        self.assertNotIn(resolved, (Path("rel-rt"), rel, link, loose))
                with mock.patch.dict(os.environ, {"XDG_RUNTIME_DIR": str(rel)}):
                    self.assertEqual(hotkey._runtime_dir(), rel)
            finally:
                os.chdir(cwd)

    def test_run_hotkey_validates_paste_key_evdev_before_clipboard_access(self) -> None:
        calls: list[list[str]] = []

        def fake_run(cmd: list[str], **kwargs) -> subprocess.CompletedProcess:
            calls.append(cmd)
            return _cp(0, "")

        with self.assertRaises(ValueError):
            run_hotkey(auto=True, paste_key_evdev=0, run_fn=fake_run)
        self.assertEqual(calls, [])


if __name__ == "__main__":
    unittest.main()
