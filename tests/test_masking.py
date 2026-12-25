import unittest

from corrector.masking import (
    check_sanity,
    is_skippable_chunk,
    join_chunks,
    mask_protected,
    split_chunks,
    unmask_protected,
)


class MaskingTest(unittest.TestCase):
    def test_masks_paths_tokens_urls_code_and_cli(self) -> None:
        text = (
            "check https://example.com/a/b and /home/example/Downloads/notes/term-1/NLP "
            "plus $linux-helper and `rm -rf x`\n"
            "git status && ls -la /home/example/Projects\n"
            "```sh\necho /tmp/foo\n```"
        )
        masked, tokens = mask_protected(text)
        self.assertEqual(len(tokens), 6)
        self.assertNotIn("https://example.com/a/b", masked)
        self.assertNotIn("/home/example/Downloads/notes/term-1/NLP", masked)
        self.assertNotIn("$linux-helper", masked)
        self.assertNotIn("`rm -rf x`", masked)
        self.assertNotIn("git status && ls -la /home/example/Projects", masked)
        self.assertNotIn("echo /tmp/foo", masked)
        self.assertEqual(unmask_protected(masked, tokens), text)

    def test_does_not_mask_inline_prose_tool_names(self) -> None:
        for text in (
            "automatic git worktress alawys sounds liek bad nah ?",
            "make sure to check a/b",
        ):
            masked, tokens = mask_protected(text)
            self.assertEqual(tokens, [], msg=text)
            self.assertEqual(masked, text)

    def test_masks_home_relative_flagless_cli_and_braced_env(self) -> None:
        text = "read ~/notes and corrector/pipeline.py plus ${HOME}\ngit status\nmake test"
        masked, tokens = mask_protected(text)
        self.assertEqual(len(tokens), 5)
        self.assertEqual(unmask_protected(masked, tokens), text)

    def test_does_not_mask_removed_project_cli_verbs_but_keeps_generic_cli(self) -> None:
        for text in (
            "ollama list",
            "ollama pull -q model",
            "apt install -y pkg",
            "dnf upgrade --refresh",
        ):
            masked, tokens = mask_protected(text)
            self.assertEqual(tokens, [], msg=text)
            self.assertEqual(masked, text)
        for text in (
            "systemctl status -l sshd",
            "journalctl -n 20 -u sshd",
            "git status",
            "make test",
        ):
            masked, tokens = mask_protected(text)
            self.assertEqual(tokens, [text], msg=text)
            self.assertEqual(masked, "⟦0⟧")

    def test_unmask_rejects_missing_duplicate_or_unknown_placeholders(self) -> None:
        tokens = ["/home/example/a", "$foo"]
        self.assertIsNone(unmask_protected("⟦0⟧ only", tokens))
        self.assertIsNone(unmask_protected("⟦0⟧ ⟦0⟧ ⟦1⟧", tokens))
        self.assertIsNone(unmask_protected("⟦0⟧ ⟦1⟧ ⟦2⟧", tokens))
        self.assertIsNone(unmask_protected("unexpected ⟦0⟧", []))

    def test_collision_with_existing_bracket_marker_skips_masking(self) -> None:
        text = "literal ⟦0⟧ and /home/example/a"
        masked, tokens = mask_protected(text)
        self.assertEqual(tokens, [])
        self.assertEqual(masked, text)

    def test_chunks_preserve_blank_lines_and_standalone_path_lines(self) -> None:
        text = "save the videos to \n/home/example/Videos/Downloads\n\nhere"
        masked, tokens = mask_protected(text)
        chunks, seps = split_chunks(masked)
        self.assertEqual(chunks, ["save the videos to ", "⟦0⟧", "here"])
        self.assertTrue(is_skippable_chunk(chunks[1]))
        self.assertFalse(is_skippable_chunk(chunks[0]))
        self.assertEqual(unmask_protected(join_chunks(chunks, seps), tokens), text)

    def test_chunks_preserve_multi_blank_separators(self) -> None:
        text = "first\n\n\nsecond\n  \nthird"
        chunks, seps = split_chunks(text)
        self.assertEqual(chunks, ["first", "second", "third"])
        self.assertEqual(seps, ["\n\n\n", "\n  \n", ""])
        self.assertEqual(join_chunks(chunks, seps), text)

    def test_per_line_chunks_preserve_single_newlines(self) -> None:
        text = "line one\nline two\n\nline three"
        chunks, seps = split_chunks(text, per_line=True)
        self.assertEqual(chunks, ["line one", "line two", "line three"])
        self.assertEqual(seps, ["\n", "\n\n", ""])
        self.assertEqual(join_chunks(chunks, seps), text)

    def test_sanity_gates(self) -> None:
        self.assertEqual(check_sanity("hello world", "hello world", "length"), "truncated")
        self.assertEqual(check_sanity("hello world", "   "), "empty")
        self.assertEqual(check_sanity("ls -la", "ls -la /no_think"), "prompt_leak")
        self.assertEqual(check_sanity("best ides?", "What are you looking for?"), "chatbot_reply")
        self.assertIsNone(check_sanity("what aru u saying", "what are you saying"))
        self.assertEqual(check_sanity("hello world today", "hi"), "length_ratio")
        self.assertEqual(
            check_sanity("please fix teh typo", "zzxxqq vvv bbb nnnn"),
            "edit_budget",
        )
        self.assertIsNone(check_sanity("I CHAGEND THT", "i changed that"))
        self.assertIsNone(check_sanity("teh posssible way", "the possible way"))
        self.assertIsNone(
            check_sanity("so option a is okay to o u saying ?", "so option a is okay too u saying?")
        )
        self.assertEqual(
            check_sanity("one two three four five six seven eight", "one two three four five six"),
            "word_drop",
        )


if __name__ == "__main__":
    unittest.main()
