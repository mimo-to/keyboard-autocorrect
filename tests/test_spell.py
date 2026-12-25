import tempfile
import unittest
from pathlib import Path
from unittest import mock

from corrector import spell


@unittest.skipUnless(spell.is_available(), "symspellpy not installed")
class SpellHintsTest(unittest.TestCase):
    def test_hints_catch_typos_and_joined_words(self) -> None:
        hints = dict(spell.build_hints("wtf hwose tilingmanagers gamesinstalled alawys CHAGEND asuprise"))
        self.assertEqual(hints["hwose"][0], "whose")
        self.assertEqual(hints["tilingmanagers"][0], "tiling managers")
        self.assertEqual(hints["gamesinstalled"][0], "games installed")
        self.assertIn("always", hints["alawys"])
        self.assertEqual(hints["CHAGEND"][0], "changed")
        self.assertEqual(hints["asuprise"][0], "surprise")

    def test_hints_protect_slang_tools_contractions_and_placeholders(self) -> None:
        text = (
            "ig bruhh nah dont cant ⟦0⟧ "
            "doesn't didn't can't Please save the file before closing the terminal window."
        )
        self.assertEqual(spell.build_hints(text), [])

    def test_hints_protect_tech_terms_and_identifier_boundaries(self) -> None:
        text = (
            "ghostty konsole vulkan stdout uinput rsync socat "
            "foo_stdout ghostty.conf example.com non-prefill"
        )
        self.assertEqual(spell.build_hints(text), [])
        hints = dict(spell.build_hints("fix teh. ...hwose"))
        self.assertEqual(hints["teh"][0], "the")
        self.assertEqual(hints["hwose"][0], "whose")

    def test_generic_protected_terms(self) -> None:
        for term in ("nah", "ig", "wtf", "bruhh", "dont", "cant", "git", "kde", "ollama", "linux"):
            self.assertIn(term, spell.GENERIC_PROTECTED)
        for term in (
            "apt", "dnf", "zypper", "brew", "vscode", "obsidian",
            "spotify", "discord", "blender", "steam",
        ):
            self.assertNotIn(term, spell.GENERIC_PROTECTED)

    def test_custom_protected_terms_suppress_single_word_hints(self) -> None:
        hints = dict(
            spell.build_hints("hwose teh", protected_terms=frozenset({"hwose"}))
        )
        self.assertNotIn("hwose", hints)
        self.assertEqual(hints["teh"][0], "the")

    def test_custom_multi_word_phrase_does_not_crash_hints(self) -> None:
        hints = dict(
            spell.build_hints(
                "alpha beta hwose",
                protected_terms=frozenset({"alpha beta"}),
            )
        )
        self.assertEqual(hints["hwose"][0], "whose")

    def test_mixed_case_protected_terms_suppress_hints(self) -> None:
        hints = dict(
            spell.build_hints("hwose teh", protected_terms=frozenset({"HwOsE"}))
        )
        self.assertNotIn("hwose", hints)
        self.assertEqual(hints["teh"][0], "the")

    def test_generic_protected_does_not_poison_suggestions(self) -> None:
        hints = spell.build_hints("bruhzz")
        for _, cands in hints:
            self.assertNotIn("bruhh", cands)

    def test_format_hints_block_empty_when_no_hints(self) -> None:
        self.assertEqual(spell.format_hints_block([]), "")
        block = spell.format_hints_block([("hwose", ["whose", "hose"])])
        self.assertIn("- hwose: whose, hose", block)

    def test_load_symspell_uses_unique_temp_file_and_cleans_up_on_error(self) -> None:
        real_replace = spell.os.replace
        replaces: list[tuple[Path, Path]] = []

        def spy_replace(src, dst) -> None:
            src_p, dst_p = Path(src), Path(dst)
            replaces.append((src_p, dst_p))
            self.assertNotEqual(src_p, dst_p.with_suffix(".tmp"))
            self.assertEqual(src_p.parent, dst_p.parent)
            real_replace(src, dst)

        try:
            with tempfile.TemporaryDirectory() as td, mock.patch.dict(
                "os.environ", {"XDG_CACHE_HOME": td}
            ), mock.patch.object(spell.os, "replace", side_effect=spy_replace):
                spell._load_symspell.cache_clear()
                cache_path = spell._cache_path()
                cache_path.parent.mkdir(parents=True, exist_ok=True)
                decoy = cache_path.with_suffix(".tmp")
                decoy.write_bytes(b"keep-me")
                self.assertIsNotNone(spell._load_symspell())
                self.assertEqual(len(replaces), 1)
                self.assertTrue(cache_path.is_file())
                self.assertEqual(decoy.read_bytes(), b"keep-me")

            with tempfile.TemporaryDirectory() as td, mock.patch.dict(
                "os.environ", {"XDG_CACHE_HOME": td}
            ), mock.patch.object(spell.os, "replace", side_effect=OSError("disk full")):
                spell._load_symspell.cache_clear()
                cache_dir = Path(td) / "keyboard-autocorrect"
                self.assertIsNotNone(spell._load_symspell())
                self.assertEqual(list(cache_dir.iterdir()), [])
        finally:
            spell._load_symspell.cache_clear()


if __name__ == "__main__":
    unittest.main()
