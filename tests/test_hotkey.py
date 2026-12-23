import subprocess
import unittest

from corrector.hotkey import format_preview, pick_text_mime, run_hotkey


def _cp(returncode: int = 0, stdout: str = "") -> subprocess.CompletedProcess[str]:
    return subprocess.CompletedProcess(args=[], returncode=returncode, stdout=stdout, stderr="")


class HotkeyTest(unittest.TestCase):
    def test_pick_text_mime_prefers_utf8(self) -> None:
        self.assertEqual(
            pick_text_mime("image/png\ntext/plain\ntext/plain;charset=utf-8\n"),
            "text/plain;charset=utf-8",
        )
        self.assertEqual(pick_text_mime("text/plain\n"), "text/plain")
        self.assertIsNone(pick_text_mime("image/png\napplication/octet-stream\n"))

    def test_skips_non_text_clipboard(self) -> None:
        calls: list[list[str]] = []

        def fake_run(cmd: list[str], **kwargs) -> subprocess.CompletedProcess[str]:
            calls.append(cmd)
            if cmd[:2] == ["wl-paste", "--list-types"]:
                return _cp(0, "image/png\n")
            return _cp(0, "")

        self.assertEqual(run_hotkey(run_fn=fake_run), 0)
        self.assertFalse(any(c[0] == "wl-copy" for c in calls))

    def test_copies_with_sensitive_and_close_fds_on_accept(self) -> None:
        calls: list[tuple[list[str], dict]] = []

        def fake_run(cmd: list[str], **kwargs) -> subprocess.CompletedProcess[str]:
            calls.append((cmd, kwargs))
            if cmd[:2] == ["wl-paste", "--list-types"]:
                return _cp(0, "text/plain;charset=utf-8\n")
            if cmd[0] == "wl-paste":
                return _cp(0, "teh typo")
            if cmd[0] == "kdialog":
                return _cp(0, "")
            return _cp(0, "")

        rc = run_hotkey(
            run_fn=fake_run,
            correct_fn=lambda text, **_: "the typo",
        )
        self.assertEqual(rc, 0)
        copy_calls = [(c, kw) for c, kw in calls if c[0] == "wl-copy"]
        self.assertEqual(len(copy_calls), 1)
        cmd, kw = copy_calls[0]
        self.assertIn("--sensitive", cmd)
        self.assertEqual(kw["input"], "the typo")
        self.assertTrue(kw["close_fds"])
        self.assertEqual(kw["stdout"], subprocess.DEVNULL)
        self.assertEqual(kw["stderr"], subprocess.DEVNULL)

    def test_cancel_leaves_clipboard_untouched(self) -> None:
        calls: list[list[str]] = []

        def fake_run(cmd: list[str], **kwargs) -> subprocess.CompletedProcess[str]:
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

        def fake_run(cmd: list[str], **kwargs) -> subprocess.CompletedProcess[str]:
            calls.append(cmd)
            if cmd[:2] == ["wl-paste", "--list-types"]:
                return _cp(0, "text/plain\n")
            if cmd[0] == "wl-paste":
                return _cp(0, "Clean text.")
            return _cp(0, "")

        rc = run_hotkey(run_fn=fake_run, correct_fn=lambda text, **_: text)
        self.assertEqual(rc, 0)
        self.assertFalse(any(c[0] in ("kdialog", "wl-copy") for c in calls))

    def test_preview_truncates_and_escapes_html(self) -> None:
        long_text = "a" * 2000
        preview = format_preview(long_text, long_text)
        self.assertIn("[truncated]", preview)
        escaped = format_preview("if x < 5 & y > 2", "if x < 5 and y > 2")
        self.assertIn("&lt; 5 &amp; y &gt; 2", escaped)
        self.assertTrue(escaped.startswith("<html><body><pre>"))


if __name__ == "__main__":
    unittest.main()
