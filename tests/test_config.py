import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from corrector.config import (
    DEFAULT_HOST,
    DEFAULT_KEEP_ALIVE,
    DEFAULT_MODEL,
    DEFAULT_TIMEOUT,
    Config,
    config_dir,
    load_config,
    parse_keep_alive,
)
from corrector.spell import GENERIC_PROTECTED


class ConfigTest(unittest.TestCase):
    def test_defaults(self) -> None:
        self.assertEqual(DEFAULT_HOST, "http://127.0.0.1:11434")
        self.assertEqual(DEFAULT_MODEL, "qwen3:1.7b")
        self.assertEqual(DEFAULT_TIMEOUT, 10.0)
        self.assertEqual(DEFAULT_KEEP_ALIVE, "5m")
        cfg = Config()
        self.assertEqual(cfg.host, DEFAULT_HOST)
        self.assertEqual(cfg.model, DEFAULT_MODEL)
        self.assertEqual(cfg.timeout, DEFAULT_TIMEOUT)
        self.assertEqual(cfg.keep_alive, DEFAULT_KEEP_ALIVE)
        self.assertTrue(cfg.use_hints)
        self.assertTrue(cfg.per_line)
        self.assertTrue(cfg.preview)
        self.assertEqual(cfg.protected_terms, GENERIC_PROTECTED)

    def test_config_dir_uses_xdg_or_home(self) -> None:
        with mock.patch.dict(os.environ, {"XDG_CONFIG_HOME": "/tmp/xdg-test"}):
            self.assertEqual(config_dir(), Path("/tmp/xdg-test/keyboard-autocorrect"))
        env = {k: v for k, v in os.environ.items() if k != "XDG_CONFIG_HOME"}
        with mock.patch.dict(os.environ, env, clear=True):
            self.assertEqual(config_dir(), Path.home() / ".config" / "keyboard-autocorrect")
        for value in ("", "relative/path"):
            with self.subTest(value=value):
                with mock.patch.dict(os.environ, {"XDG_CONFIG_HOME": value}):
                    self.assertEqual(
                        config_dir(), Path.home() / ".config" / "keyboard-autocorrect"
                    )

    def test_loads_toml_from_explicit_path(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            p = Path(td) / "config.toml"
            p.write_text(
                'host = "http://127.0.0.1:9999"\nmodel = "other:1b"\ntimeout = 3\n'
                'keep_alive = 120\nuse_hints = false\nper_line = false\npreview = false\n',
                encoding="utf-8",
            )
            cfg = load_config(p)
            self.assertEqual(cfg.host, "http://127.0.0.1:9999")
            self.assertEqual(cfg.model, "other:1b")
            self.assertEqual(cfg.timeout, 3.0)
            self.assertEqual(cfg.keep_alive, 120)
            self.assertFalse(cfg.use_hints)
            self.assertFalse(cfg.per_line)
            self.assertFalse(cfg.preview)

    def test_explicit_missing_path_raises(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            with self.assertRaises(FileNotFoundError):
                load_config(Path(td) / "missing.toml")

    def test_extra_protected_and_dictionary_merge(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            base = Path(td)
            (base / "config.toml").write_text(
                'extra_protected = [" FooBar ", "Alpha Beta", ""]\n', encoding="utf-8"
            )
            (base / "dictionary.txt").write_text(
                "# comment\n\n  CustomTerm  \nmy phrase\n#hidden\n", encoding="utf-8"
            )
            cfg = load_config(base / "config.toml")
            self.assertIn("foobar", cfg.protected_terms)
            self.assertIn("alpha beta", cfg.protected_terms)
            self.assertIn("customterm", cfg.protected_terms)
            self.assertIn("my phrase", cfg.protected_terms)
            self.assertNotIn("", cfg.protected_terms)
            self.assertNotIn("#hidden", cfg.protected_terms)
            self.assertTrue(GENERIC_PROTECTED.issubset(cfg.protected_terms))

    def test_default_path_falls_back_and_reads_dictionary(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            cfg_dir = Path(td) / "keyboard-autocorrect"
            cfg_dir.mkdir()
            (cfg_dir / "dictionary.txt").write_text("DictWord\n", encoding="utf-8")
            with mock.patch.dict(os.environ, {"XDG_CONFIG_HOME": td}):
                cfg = load_config()
            self.assertEqual(cfg, Config(protected_terms=frozenset(GENERIC_PROTECTED | {"dictword"})))

    def test_invalid_values_raise_value_error(self) -> None:
        cases = [
            'host = 123\n',
            'model = true\n',
            'timeout = 0\n',
            'timeout = -1\n',
            'timeout = true\n',
            'timeout = "10"\n',
            'timeout = nan\n',
            'timeout = inf\n',
            'host = ""\n',
            'host = "   "\n',
            'host = "file:///etc/passwd"\n',
            'host = "http://"\n',
            'host = "https://"\n',
            'host = "http://127.0.0.1:11434\\n"\n',
            'host = "http://127.0.0.1:11434 "\n',
            'model = ""\n',
            'model = "   "\n',
            'keep_alive = 1.5\n',
            'keep_alive = true\n',
            'keep_alive = -2\n',
            'keep_alive = "  "\n',
            'extra_protected = ["foo\\nbar"]\n',
            'extra_protected = ["foo\\rbar"]\n',
            'use_hints = 1\n',
            'per_line = "yes"\n',
            'preview = 0\n',
            'extra_protected = "foo"\n',
            'extra_protected = [1]\n',
            'unknown_key = 1\n',
        ]
        for text in cases:
            with self.subTest(text=text), tempfile.TemporaryDirectory() as td:
                p = Path(td) / "config.toml"
                p.write_text(text, encoding="utf-8")
                with self.assertRaises(ValueError):
                    load_config(p)

    def test_keep_alive_minus_one_is_valid(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            p = Path(td) / "config.toml"
            p.write_text('keep_alive = -1\n', encoding="utf-8")
            self.assertEqual(load_config(p).keep_alive, -1)
            p.write_text('keep_alive = " 5m "\n', encoding="utf-8")
            self.assertEqual(load_config(p).keep_alive, "5m")

    def test_config_path_directory_raises(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            with self.assertRaises(IsADirectoryError):
                load_config(Path(td))

    def test_parse_keep_alive(self) -> None:
        self.assertEqual(parse_keep_alive("-1"), -1)
        self.assertEqual(parse_keep_alive("30"), 30)
        self.assertEqual(parse_keep_alive(" 30 "), 30)
        self.assertEqual(parse_keep_alive("5m"), "5m")
        self.assertEqual(parse_keep_alive(" 5m "), "5m")
        self.assertEqual(parse_keep_alive("1_0"), "1_0")
        self.assertEqual(parse_keep_alive("²"), "²")
        with self.assertRaises(ValueError):
            parse_keep_alive("-2")
        with self.assertRaises(ValueError):
            parse_keep_alive("  ")

    def test_no_user_config_returns_defaults_without_reading(self) -> None:
        cfg = load_config("/nonexistent/config.toml", no_user_config=True)
        self.assertEqual(cfg, Config())

    def test_paste_key_evdev_default_override_and_validation(self) -> None:
        self.assertEqual(Config().paste_key_evdev, 47)
        with tempfile.TemporaryDirectory() as td:
            p = Path(td) / "config.toml"
            p.write_text("paste_key_evdev = 30\n", encoding="utf-8")
            self.assertEqual(load_config(p).paste_key_evdev, 30)
            for valid in (1, 767):
                with self.subTest(valid=valid):
                    p.write_text(f"paste_key_evdev = {valid}\n", encoding="utf-8")
                    self.assertEqual(load_config(p).paste_key_evdev, valid)
            for bad in ("true", "0", "-1", "768", "47.0", '"47"'):
                with self.subTest(bad=bad):
                    p.write_text(f"paste_key_evdev = {bad}\n", encoding="utf-8")
                    with self.assertRaises(ValueError):
                        load_config(p)


if __name__ == "__main__":
    unittest.main()
