import unittest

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
            "paru", "pacman", "herder", "opencode", "wordwrap", "cachyos",
            "endeavouros", "deadlock", "ades", "ade", "krunner", "arch",
            "figma", "pydantic", "zoxide",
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


if __name__ == "__main__":
    unittest.main()
