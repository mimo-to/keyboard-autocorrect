import io
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from corrector import pipeline
from corrector.pipeline import (
    SYSTEM_PROMPT,
    RunStats,
    build_system_prompt,
    build_user_message,
    correct_text,
    ollama_generate,
    should_disable_thinking,
)
from corrector.spell import GENERIC_PROTECTED


class PipelineTest(unittest.TestCase):
    def test_should_disable_thinking_guard(self) -> None:
        self.assertTrue(
            should_disable_thinking(
                {"capabilities": ["completion", "thinking"], "thinking": {"values": [False, True]}}
            )
        )
        self.assertFalse(
            should_disable_thinking(
                {"capabilities": ["completion"], "thinking": {"values": [False]}}
            )
        )
        self.assertFalse(
            should_disable_thinking(
                {"capabilities": ["completion", "thinking"], "thinking": {"values": [False]}}
            )
        )
        self.assertFalse(
            should_disable_thinking(
                {"capabilities": ["completion", "thinking"], "thinking": {"values": [True]}}
            )
        )
        self.assertFalse(
            should_disable_thinking(
                {"capabilities": ["completion"], "thinking": {"values": [0, 1]}}
            )
        )

    def test_build_user_message_wraps_in_text_tags(self) -> None:
        msg = build_user_message("git status && ls -la /tmp")
        self.assertTrue(msg.startswith("<text>\ngit status && ls -la /tmp\n</text>\n"))
        self.assertIn("inside <text> above", msg)
        self.assertNotIn("Suspected typos", msg)
        with_hints = build_user_message("wtf hwose fault", [("hwose", ["whose", "hose"])])
        self.assertIn("Suspected typos", with_hints)
        self.assertIn("- hwose: whose, hose", with_hints)

    def test_preserves_placeholders_and_skips_pure_path_and_cli_chunks(self) -> None:
        seen: list[str] = []

        def fake_gen(chunk: str, no_think: bool) -> tuple[str, str]:
            seen.append(chunk)
            return chunk.replace("teh", "the"), "stop"

        text = "fix teh path\n/home/example/Videos/Downloads\n\ngit status && ls -la /home/example/Projects"
        stats = RunStats()
        out = correct_text(text, generate_fn=fake_gen, stats=stats)
        self.assertEqual(
            out,
            "fix the path\n/home/example/Videos/Downloads\n\ngit status && ls -la /home/example/Projects",
        )
        self.assertEqual(seen, ["fix teh path"])
        self.assertEqual(stats.chunks_skipped, 2)
        self.assertEqual(stats.chunks_accepted, 1)

    def test_falls_back_on_placeholder_drop_and_sanity_failure(self) -> None:
        def drop_placeholder(chunk: str, no_think: bool) -> tuple[str, str]:
            return "check please", "stop"

        text = "check $linux-helper please"
        stats = RunStats()
        out = correct_text(text, generate_fn=drop_placeholder, stats=stats)
        self.assertEqual(out, text)
        self.assertEqual(stats.reject_reasons, ["placeholder_mismatch"])

        def leak_gen(chunk: str, no_think: bool) -> tuple[str, str]:
            return chunk + " /no_think", "stop"

        stats2 = RunStats()
        out2 = correct_text("fix teh typo", generate_fn=leak_gen, stats=stats2)
        self.assertEqual(out2, "fix teh typo")
        self.assertEqual(stats2.reject_reasons, ["prompt_leak"])

    def test_falls_back_on_backend_error(self) -> None:
        def boom(chunk: str, no_think: bool) -> tuple[str, str]:
            raise TimeoutError("timed out")

        stats = RunStats()
        out = correct_text("fix teh typo", generate_fn=boom, stats=stats)
        self.assertEqual(out, "fix teh typo")
        self.assertEqual(stats.reject_reasons, ["backend_error"])

    def test_strips_clean_outer_text_wrapper(self) -> None:
        def wrapped(chunk: str, no_think: bool) -> tuple[str, str]:
            return "<text>\nfix the typo\n</text>", "stop"

        out = correct_text("fix teh typo", generate_fn=wrapped)
        self.assertEqual(out, "fix the typo")

    def test_restores_dropped_trailing_question_mark(self) -> None:
        out = correct_text(
            "why is this broken ?",
            generate_fn=lambda chunk, _nt: ("why is this broken", "stop"),
        )
        self.assertEqual(out, "why is this broken ?")

    def test_size_limit_and_circuit_breaker(self) -> None:
        stats = RunStats()
        huge = "a " * 5000
        self.assertEqual(correct_text(huge, stats=stats), huge)
        self.assertEqual(stats.reject_reasons, ["input_too_large"])

        calls = 0

        def fail_once(chunk: str, no_think: bool) -> tuple[str, str]:
            nonlocal calls
            calls += 1
            raise TimeoutError("down")

        stats2 = RunStats()
        out = correct_text("first line\nsecond line\nthird line", generate_fn=fail_once, stats=stats2)
        self.assertEqual(out, "first line\nsecond line\nthird line")
        self.assertEqual(calls, 1)
        self.assertEqual(stats2.reject_reasons, ["backend_error"])

    def test_correct_text_forwards_protected_terms(self) -> None:
        captured: list[dict] = []

        def fake_post(url, payload, timeout):
            captured.append(payload)
            return {"message": {"content": "hwose teh"}, "done_reason": "stop"}

        terms = frozenset(GENERIC_PROTECTED | {"hwose", "my phrase"})
        with (
            mock.patch.object(pipeline, "_post_json", fake_post),
            mock.patch.object(pipeline, "fetch_disable_thinking", lambda **_: False),
        ):
            out = correct_text("hwose teh", protected_terms=terms)
        self.assertEqual(out, "hwose teh")
        self.assertEqual(len(captured), 1)
        system = captured[0]["messages"][0]["content"]
        self.assertIn("my phrase", system)
        self.assertIn("hwose", system)
        user = captured[0]["messages"][1]["content"]
        self.assertIn("- teh:", user)
        self.assertNotIn("- hwose:", user)

    def _run_main(self, argv: list[str]) -> tuple[int, str, dict]:
        captured: dict = {}

        def fake_correct(text, **kwargs):
            captured.update(kwargs)
            captured["text"] = text
            return "corrected"

        out = io.StringIO()
        with (
            mock.patch.object(sys, "argv", ["pipeline.py", *argv]),
            mock.patch.object(sys, "stdin", io.StringIO("raw input")),
            mock.patch.object(sys, "stdout", out),
            mock.patch.object(pipeline, "correct_text", fake_correct),
        ):
            rc = pipeline.main()
        return rc, out.getvalue(), captured

    def test_main_loads_config_without_cli_overrides(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            cfg_path = Path(td) / "config.toml"
            cfg_path.write_text(
                'host = "http://127.0.0.1:9999"\nmodel = "cfg-model"\ntimeout = 3\n'
                'keep_alive = 120\nuse_hints = false\nper_line = false\n'
                'extra_protected = ["CustomTerm", "my phrase"]\n',
                encoding="utf-8",
            )
            rc, out, captured = self._run_main(["--config", str(cfg_path)])
            self.assertEqual(rc, 0)
            self.assertEqual(out, "corrected")
            self.assertEqual(captured["host"], "http://127.0.0.1:9999")
            self.assertEqual(captured["model"], "cfg-model")
            self.assertEqual(captured["timeout"], 3.0)
            self.assertEqual(captured["keep_alive"], 120)
            self.assertFalse(captured["use_hints"])
            self.assertFalse(captured["per_line"])
            self.assertIn("customterm", captured["protected_terms"])
            self.assertIn("my phrase", captured["protected_terms"])
            self.assertTrue(GENERIC_PROTECTED.issubset(captured["protected_terms"]))

    def test_main_cli_overrides_config_and_paragraphs(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            cfg_path = Path(td) / "config.toml"
            cfg_path.write_text(
                'host = "http://127.0.0.1:9999"\nmodel = "cfg-model"\ntimeout = 3\n'
                'keep_alive = 120\nuse_hints = false\nper_line = true\n',
                encoding="utf-8",
            )
            _, _, captured = self._run_main(
                [
                    "--config", str(cfg_path),
                    "--model", "cli-model",
                    "--host", "http://127.0.0.1:1111",
                    "--timeout", "2.5",
                    "--keep-alive", "30",
                    "--hints",
                    "--paragraphs",
                ]
            )
            self.assertEqual(captured["model"], "cli-model")
            self.assertEqual(captured["host"], "http://127.0.0.1:1111")
            self.assertEqual(captured["timeout"], 2.5)
            self.assertEqual(captured["keep_alive"], 30)
            self.assertTrue(captured["use_hints"])
            self.assertFalse(captured["per_line"])

    def test_main_no_user_config_and_legacy_flags(self) -> None:
        _, _, captured = self._run_main(["--no-user-config", "--no-hints", "--per-line"])
        self.assertEqual(captured["model"], pipeline.DEFAULT_MODEL)
        self.assertEqual(captured["host"], pipeline.DEFAULT_HOST)
        self.assertFalse(captured["use_hints"])
        self.assertTrue(captured["per_line"])
        _, _, captured2 = self._run_main(["--no-user-config", "--no-per-line"])
        self.assertFalse(captured2["per_line"])

    def test_main_keep_alive_minus_one_passes_int(self) -> None:
        _, _, captured = self._run_main(["--no-user-config", "--keep-alive", "-1"])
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

    def test_correct_text_rejects_newline_protected_term_even_with_generate_fn(self) -> None:
        with self.assertRaises(ValueError):
            correct_text(
                "clean text",
                use_hints=False,
                protected_terms=frozenset({"bad\nterm"}),
                generate_fn=lambda chunk, _nt: (chunk, "stop"),
            )

    def test_system_prompt_includes_generic_protected_lexicon(self) -> None:
        for term in GENERIC_PROTECTED:
            self.assertIn(term, SYSTEM_PROMPT)
        expected_clause = (
            "Never change these words: " + ", ".join(sorted(GENERIC_PROTECTED | {"u"})) + "."
        )
        self.assertIn(expected_clause, SYSTEM_PROMPT)
        self.assertEqual(build_system_prompt(), SYSTEM_PROMPT)
        self.assertEqual(build_system_prompt(GENERIC_PROTECTED), SYSTEM_PROMPT)

    def test_build_system_prompt_custom_terms(self) -> None:
        prompt = build_system_prompt(frozenset({"zebra", "My Phrase"}))
        self.assertIn("Never change these words: my phrase, u, zebra.", prompt)
        self.assertNotIn("My Phrase", prompt)
        self.assertTrue(prompt.startswith("You fix typing errors only.\nRules:\n"))
        self.assertTrue(prompt.endswith("- Keep line breaks and punctuation unchanged."))

    def test_ollama_generate_uses_system_prompt(self) -> None:
        captured: dict = {}

        def fake_post(url, payload, timeout):
            captured.update(url=url, payload=payload, timeout=timeout)
            return {"message": {"content": "fixed"}, "done_reason": "stop"}

        with mock.patch.object(pipeline, "_post_json", fake_post):
            custom = build_system_prompt(frozenset({"zebra", "my phrase"}))
            out, _ = ollama_generate("hte zebra", False, system_prompt=custom)
            self.assertEqual(out, "fixed")
            content = captured["payload"]["messages"][0]["content"]
            self.assertEqual(content, custom)
            self.assertIn("my phrase", content)
            out2, _ = ollama_generate("hte", False)
            self.assertEqual(captured["payload"]["messages"][0]["content"], SYSTEM_PROMPT)

    def test_caps_probe_uses_default_and_caller_timeout(self) -> None:
        timeouts: list[tuple[str, float]] = []

        def fake_post(url, payload, timeout):
            timeouts.append((url, timeout))
            if url.endswith("/api/show"):
                return {"capabilities": ["completion"]}
            return {"message": {"content": "fixed"}, "done_reason": "stop"}

        with mock.patch.object(pipeline, "_post_json", fake_post):
            self.assertFalse(pipeline.fetch_disable_thinking(use_cache=False))
            self.assertEqual(timeouts, [("http://127.0.0.1:11434/api/show", pipeline.DEFAULT_TIMEOUT)])

        timeouts.clear()
        with tempfile.TemporaryDirectory() as td, mock.patch.dict(
            "os.environ", {"XDG_CACHE_HOME": td}
        ), mock.patch.object(pipeline, "_post_json", fake_post):
            correct_text("teh typo", timeout=3.5, use_hints=False)
        self.assertEqual(timeouts[0], ("http://127.0.0.1:11434/api/show", 3.5))

    def test_fetch_disable_thinking_writes_cache_atomically_and_cleans_up_on_error(self) -> None:
        real_replace = pipeline.os.replace
        replaces: list[tuple[Path, Path]] = []

        def spy_replace(src, dst) -> None:
            src_p, dst_p = Path(src), Path(dst)
            replaces.append((src_p, dst_p))
            self.assertNotEqual(src_p, dst_p)
            self.assertEqual(src_p.parent, dst_p.parent)
            self.assertIn("qwen3:1.7b", src_p.read_text(encoding="utf-8"))
            real_replace(src, dst)

        with tempfile.TemporaryDirectory() as td, mock.patch.dict(
            "os.environ", {"XDG_CACHE_HOME": td}
        ), mock.patch.object(
            pipeline,
            "_post_json",
            lambda _u, _p, _t: {
                "capabilities": ["completion", "thinking"],
                "thinking": {"values": [False, True]},
            },
        ), mock.patch.object(pipeline.os, "replace", side_effect=spy_replace):
            self.assertTrue(pipeline.fetch_disable_thinking(use_cache=True))
            cache_dir = Path(td) / "keyboard-autocorrect"
            self.assertEqual(len(replaces), 1)
            self.assertEqual(list(cache_dir.iterdir()), [cache_dir / "model_caps.json"])

        with tempfile.TemporaryDirectory() as td, mock.patch.dict(
            "os.environ", {"XDG_CACHE_HOME": td}
        ), mock.patch.object(
            pipeline,
            "_post_json",
            lambda _u, _p, _t: {"capabilities": ["completion"]},
        ), mock.patch.object(pipeline.os, "replace", side_effect=OSError("disk full")):
            self.assertFalse(pipeline.fetch_disable_thinking(use_cache=True))
            cache_dir = Path(td) / "keyboard-autocorrect"
            self.assertEqual(list(cache_dir.iterdir()), [])


if __name__ == "__main__":
    unittest.main()
