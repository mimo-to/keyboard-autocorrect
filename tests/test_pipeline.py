import unittest

from corrector.pipeline import (
    SYSTEM_PROMPT,
    RunStats,
    build_user_message,
    correct_text,
    should_disable_thinking,
)
from corrector.spell import NEVER_TOUCH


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

        text = "fix teh path\n/home/mimo/Videos/Downloads\n\ngit status && ls -la /home/mimo/Projects"
        stats = RunStats()
        out = correct_text(text, generate_fn=fake_gen, stats=stats)
        self.assertEqual(
            out,
            "fix the path\n/home/mimo/Videos/Downloads\n\ngit status && ls -la /home/mimo/Projects",
        )
        self.assertEqual(seen, ["fix teh path"])
        self.assertEqual(stats.chunks_skipped, 2)
        self.assertEqual(stats.chunks_accepted, 1)

    def test_falls_back_on_placeholder_drop_and_sanity_failure(self) -> None:
        def drop_placeholder(chunk: str, no_think: bool) -> tuple[str, str]:
            return "check please", "stop"

        text = "check $cachyos-sysadmin please"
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

    def test_system_prompt_includes_never_touch_lexicon(self) -> None:
        for term in NEVER_TOUCH:
            self.assertIn(term, SYSTEM_PROMPT)


if __name__ == "__main__":
    unittest.main()
